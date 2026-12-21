import { getApiBase } from "./api";
import type { MeetingAudioFrame } from "./meeting-audio";
import type {
  MeetingRecord,
  MeetingSourceMode,
  MeetingTranscriptUtterance,
  SlideRecord,
} from "./types";

export type MeetingWsState = "idle" | "connecting" | "open" | "closing" | "closed" | "error";
export type MeetingSseConnectionState = "idle" | "connecting" | "connected" | "error";
export type MeetingSseEventName =
  | "meeting.state"
  | "meeting.status"
  | "transcript.partial"
  | "transcript.final"
  | "agent.status"
  | "slide.updated"
  | "meeting.error";

export interface MeetingSseEvent<T = Record<string, unknown>> {
  event: MeetingSseEventName;
  event_seq?: number;
  meeting_id?: string;
  emitted_at?: string;
  payload: T;
}

export interface MeetingWsTelemetry {
  bufferedAmount: number;
  framesSent: number;
  framesDropped: number;
}

const MAX_BUFFERED_BYTES = 256 * 1024;
const MAX_PENDING_FRAMES = 25;

export function buildMeetingWsUrl(meetingId: string, tenantId: string): string {
  const apiBase = getApiBase();
  const path = `${apiBase}/api/meetings/${encodeURIComponent(meetingId)}/stream`;
  const qs = tenantId.trim() ? `?tenant_id=${encodeURIComponent(tenantId.trim())}` : "";
  if (typeof window === "undefined") return `${path}${qs}`;
  if (/^https?:\/\//i.test(path)) {
    const u = new URL(path);
    u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
    return `${u.toString()}${qs}`;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}${qs}`;
}

export function encodePcmAudioPacket(seq: number, clientTsMs: number, pcm16: ArrayBuffer): Uint8Array {
  const payload = new Uint8Array(pcm16);
  const packet = new Uint8Array(12 + payload.byteLength);
  const view = new DataView(packet.buffer);
  view.setUint32(0, seq >>> 0, true);
  view.setUint32(4, clientTsMs >>> 0, true);
  view.setUint32(8, Math.floor(clientTsMs / 0x100000000) >>> 0, true);
  packet.set(payload, 12);
  return packet;
}

/**
 * WebSocket PCM16 binary transport targeting WS /api/meetings/{id}/stream
 * with bounded queue backpressure telemetry and zero periodic timer.
 */
export class MeetingAudioStreamer {
  private ws: WebSocket | null = null;
  private pending: Uint8Array[] = [];
  private framesSent = 0;
  private framesDropped = 0;
  private onStateChange?: (state: MeetingWsState) => void;
  private onBackpressureDrop?: (telemetry: MeetingWsTelemetry) => void;
  private onTelemetry?: (telemetry: MeetingWsTelemetry) => void;
  private onServerMessage?: (msg: Record<string, unknown>) => void;

  connect(options: {
    meetingId: string;
    tenantId: string;
    sourceMode: MeetingSourceMode;
    onStateChange?: (state: MeetingWsState) => void;
    onBackpressureDrop?: (telemetry: MeetingWsTelemetry) => void;
    onTelemetry?: (telemetry: MeetingWsTelemetry) => void;
    onServerMessage?: (msg: Record<string, unknown>) => void;
  }): Promise<void> {
    this.close();
    this.onStateChange = options.onStateChange;
    this.onBackpressureDrop = options.onBackpressureDrop;
    this.onTelemetry = options.onTelemetry;
    this.onServerMessage = options.onServerMessage;
    this.pending = [];
    this.framesSent = 0;
    this.framesDropped = 0;

    const url = buildMeetingWsUrl(options.meetingId, options.tenantId);
    this.onStateChange?.("connecting");

    return new Promise((resolve, reject) => {
      let settled = false;
      const ws = new WebSocket(url);
      ws.binaryType = "arraybuffer";
      this.ws = ws;

      ws.onopen = () => {
        this.onStateChange?.("open");
        ws.send(JSON.stringify({
          type: "hello",
          sample_rate: 16000,
          channels: 1,
          format: "pcm_s16le",
          source_mode: options.sourceMode,
        }));
        this.flushPending();
        settled = true;
        resolve();
      };

      ws.onmessage = (ev) => {
        if (typeof ev.data !== "string") return;
        try {
          this.onServerMessage?.(JSON.parse(ev.data) as Record<string, unknown>);
        } catch {
          // Ignore non-JSON frames
        }
      };

      ws.onerror = () => {
        this.onStateChange?.("error");
        if (!settled) {
          settled = true;
          reject(new Error("WebSocket 音訊串流連線失敗"));
        }
      };

      ws.onclose = () => {
        if (this.ws === ws) this.ws = null;
        this.onStateChange?.("closed");
        if (!settled) {
          settled = true;
          reject(new Error("WebSocket 音訊串流在握手前關閉"));
        }
      };
    });
  }

  private emitTelemetry(): MeetingWsTelemetry {
    const telemetry: MeetingWsTelemetry = {
      bufferedAmount: this.ws?.bufferedAmount ?? 0,
      framesSent: this.framesSent,
      framesDropped: this.framesDropped,
    };
    this.onTelemetry?.(telemetry);
    return telemetry;
  }

  private flushPending(): void {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    while (this.pending.length > 0 && ws.bufferedAmount <= MAX_BUFFERED_BYTES) {
      const next = this.pending.shift();
      if (!next) break;
      ws.send(next);
      this.framesSent += 1;
    }
    this.emitTelemetry();
  }

  sendFrame(frame: MeetingAudioFrame): void {
    const packet = encodePcmAudioPacket(frame.seq, frame.clientTsMs, frame.pcm16);
    const ws = this.ws;
    if (!ws || ws.readyState === WebSocket.CONNECTING) {
      if (this.pending.length >= MAX_PENDING_FRAMES) {
        this.pending.shift();
        this.framesDropped += 1;
        this.onBackpressureDrop?.(this.emitTelemetry());
      }
      this.pending.push(packet);
      return;
    }
    if (ws.readyState !== WebSocket.OPEN) return;

    this.flushPending();
    if (ws.bufferedAmount > MAX_BUFFERED_BYTES) {
      this.framesDropped += 1;
      this.onBackpressureDrop?.(this.emitTelemetry());
      return;
    }
    ws.send(packet);
    this.framesSent += 1;
    this.emitTelemetry();
  }

  sendControl(type: "pause" | "resume" | "stop"): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type }));
    }
  }

  close(): void {
    const ws = this.ws;
    this.ws = null;
    this.pending = [];
    if (!ws) return;
    if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
      this.onStateChange?.("closing");
      try {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "stop" }));
        }
        ws.close(1000, "client_stop");
      } catch {
        // Ignore close errors
      }
    }
  }
}

export interface MeetingSseHandlers {
  tenantId: string;
  meetingId: string;
  onStateChange: (state: MeetingSseConnectionState) => void;
  onMeetingState?: (meeting: MeetingRecord) => void;
  onTranscriptPartial?: (utterance: MeetingTranscriptUtterance) => void;
  onTranscriptFinal?: (utterance: MeetingTranscriptUtterance) => void;
  onAgentStatus?: (payload: { status: string; detail?: string }) => void;
  onSlideUpdated?: (payload: {
    deck_revision?: number;
    slides?: SlideRecord[];
    deleted_slide_ids?: string[];
  }) => void;
  onError?: (payload: { error_code?: string; error_message?: string }) => void;
}

/**
 * fetch()-based SSE consumer for GET /api/meetings/{id}/events
 * with X-Tenant-Id header and Last-Event-ID reconnect.
 */
export function subscribeMeetingEvents(handlers: MeetingSseHandlers): () => void {
  let closed = false;
  let controller = new AbortController();
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let backoffMs = 1000;
  let lastEventId = "";

  const scheduleReconnect = () => {
    if (closed) return;
    retryTimer = setTimeout(() => {
      if (!closed) void connect();
    }, backoffMs);
    backoffMs = Math.min(backoffMs * 2, 30000);
  };

  const dispatchEvent = (name: string, rawData: string) => {
    try {
      const parsed = JSON.parse(rawData) as Record<string, unknown>;
      const payload =
        parsed.payload && typeof parsed.payload === "object"
          ? (parsed.payload as Record<string, unknown>)
          : parsed;
      const evtName = typeof parsed.event === "string" && name === "message" ? parsed.event : name;

      if (evtName === "meeting.state" || evtName === "meeting.status") {
        const m = (payload.meeting as MeetingRecord | undefined) ?? (payload as unknown as MeetingRecord);
        if (m && m.meeting_id) handlers.onMeetingState?.(m);
      } else if (evtName === "transcript.partial") handlers.onTranscriptPartial?.(payload as unknown as MeetingTranscriptUtterance);
      else if (evtName === "transcript.final") handlers.onTranscriptFinal?.(payload as unknown as MeetingTranscriptUtterance);
      else if (evtName === "agent.status") handlers.onAgentStatus?.(payload as { status: string; detail?: string });
      else if (evtName === "slide.updated") handlers.onSlideUpdated?.(payload as { deck_revision?: number; slides?: SlideRecord[]; deleted_slide_ids?: string[] });
      else if (evtName === "meeting.error") handlers.onError?.(payload as { error_code?: string; error_message?: string });
    } catch {
      // Ignore malformed SSE JSON payloads
    }
  };

  const connect = async () => {
    if (closed) return;
    controller = new AbortController();
    handlers.onStateChange("connecting");

    const apiBase = getApiBase();
    const url = `${apiBase}/api/meetings/${encodeURIComponent(handlers.meetingId)}/events`;
    const headers: Record<string, string> = { Accept: "text/event-stream" };
    if (handlers.tenantId.trim()) headers["X-Tenant-Id"] = handlers.tenantId.trim();
    if (lastEventId) headers["Last-Event-ID"] = lastEventId;

    try {
      const res = await fetch(url, { method: "GET", headers, signal: controller.signal, cache: "no-store" });
      if (!res.ok || !res.body) {
        handlers.onStateChange("error");
        scheduleReconnect();
        return;
      }

      handlers.onStateChange("connected");
      backoffMs = 1000;

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let eventName = "message";
      let dataLines: string[] = [];

      const flush = () => {
        if (dataLines.length === 0) {
          eventName = "message";
          return;
        }
        dispatchEvent(eventName, dataLines.join("\n"));
        eventName = "message";
        dataLines = [];
      };

      while (!closed) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (line === "") flush();
          else if (line.startsWith(":")) continue;
          else if (line.startsWith("id:")) lastEventId = line.slice(3).trim();
          else if (line.startsWith("event:")) eventName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
        }
      }

      if (!closed) {
        handlers.onStateChange("error");
        scheduleReconnect();
      }
    } catch (err) {
      if (closed || (err instanceof DOMException && err.name === "AbortError")) return;
      handlers.onStateChange("error");
      scheduleReconnect();
    }
  };

  void connect();

  return () => {
    closed = true;
    if (retryTimer) clearTimeout(retryTimer);
    controller.abort();
    handlers.onStateChange("idle");
  };
}

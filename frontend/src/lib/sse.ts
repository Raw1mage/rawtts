import { getApiBase } from "./api";
import type { JobProgressEvent } from "./types";

export type SseConnectionState =
  | "idle"
  | "connecting"
  | "connected"
  | "error";

export interface SseSubscriptionOptions {
  tenantId?: string;
  onProgress: (event: JobProgressEvent) => void;
  onStateChange: (state: SseConnectionState) => void;
}

/**
 * Connect to /api/events using fetch() + ReadableStream with optional
 * X-Tenant-Id header and exponential backoff reconnect.
 */
export function subscribeJobEvents(
  options: SseSubscriptionOptions,
): () => void {
  const { tenantId, onProgress, onStateChange } = options;

  let closed = false;
  let controller = new AbortController();
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let backoffMs = 1000;

  const scheduleReconnect = () => {
    if (closed) return;
    retryTimer = setTimeout(() => {
      if (!closed) {
        void connect();
      }
    }, backoffMs);
    backoffMs = Math.min(backoffMs * 2, 30000);
  };

  const connect = async () => {
    if (closed) return;
    controller = new AbortController();
    onStateChange("connecting");

    const apiBase = getApiBase();
    const url = `${apiBase}/api/events`;
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
    };
    if (tenantId && tenantId.trim()) {
      headers["X-Tenant-Id"] = tenantId.trim();
    }

    try {
      const res = await fetch(url, {
        method: "GET",
        headers,
        signal: controller.signal,
        cache: "no-store",
      });

      if (!res.ok || !res.body) {
        onStateChange("error");
        scheduleReconnect();
        return;
      }

      onStateChange("connected");
      backoffMs = 1000;

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let eventName = "message";
      let dataLines: string[] = [];

      const flushEvent = () => {
        if (dataLines.length === 0) {
          eventName = "message";
          return;
        }
        const rawData = dataLines.join("\n");
        if (eventName === "job.progress") {
          try {
            const parsed = JSON.parse(rawData) as JobProgressEvent;
            onProgress(parsed);
          } catch {
            // Ignore malformed JSON frames
          }
        }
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
          if (line === "") {
            flushEvent();
          } else if (line.startsWith(":")) {
            // Keepalive comment
          } else if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trimStart());
          }
        }
      }

      if (!closed) {
        onStateChange("error");
        scheduleReconnect();
      }
    } catch (err) {
      if (closed || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      onStateChange("error");
      scheduleReconnect();
    }
  };

  void connect();

  return () => {
    closed = true;
    if (retryTimer !== null) {
      clearTimeout(retryTimer);
    }
    controller.abort();
  };
}

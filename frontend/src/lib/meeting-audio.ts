import { getBasePath } from "./api";
import type { MeetingSourceMode } from "./types";

export type AudioSourceMode = MeetingSourceMode;

export interface MeetingAudioFrame {
  seq: number;
  clientTsMs: number;
  pcm16: ArrayBuffer;
  sampleCount: number;
  durationMs: number;
  rms: number;
  peak: number;
  clipped: boolean;
}

export interface MeetingAudioTelemetry {
  rms: number;
  peak: number;
  clipped: boolean;
  totalDurationMs: number;
  framesEmitted: number;
}

export type MeetingAudioErrorCode =
  | "AUDIO_API_UNSUPPORTED"
  | "AUDIO_MIC_PERMISSION_DENIED"
  | "AUDIO_TAB_PERMISSION_DENIED"
  | "AUDIO_TAB_TRACK_MISSING"
  | "AUDIO_WORKLET_LOAD_FAILED"
  | "AUDIO_TRACK_ENDED";

export class MeetingAudioError extends Error {
  readonly code: MeetingAudioErrorCode;

  constructor(code: MeetingAudioErrorCode, message: string) {
    super(message);
    this.name = "MeetingAudioError";
    this.code = code;
  }
}

export interface MeetingAudioCallbacks {
  onFrame: (frame: MeetingAudioFrame) => void;
  onTelemetry?: (telemetry: MeetingAudioTelemetry) => void;
  onTrackEnded?: (source: "mic" | "tab") => void;
}

export function resolveWorkletUrl(): string {
  const base = getBasePath();
  return `${base}/worklets/pcm16-downsampler.js`;
}

export function isDisplayMediaAudioSupported(): boolean {
  if (typeof navigator === "undefined" || !navigator.mediaDevices) return false;
  return typeof navigator.mediaDevices.getDisplayMedia === "function";
}

function stopStreamTracks(stream: MediaStream | null): void {
  if (!stream) return;
  for (const track of stream.getTracks()) {
    try {
      track.onended = null;
      track.stop();
    } catch {
      // Ignore already-stopped track errors
    }
  }
}

/**
 * Dual-source WebAudio capturer supporting `mic` and `mic_and_tab`.
 * Mixes streams via GainNodes into a same-origin AudioWorkletNode that emits
 * 16 kHz mono PCM16 200 ms frames without any periodic timer polling.
 */
export class MeetingAudioCapturer {
  private audioCtx: AudioContext | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private micStream: MediaStream | null = null;
  private displayStream: MediaStream | null = null;
  private micSource: MediaStreamAudioSourceNode | null = null;
  private tabSource: MediaStreamAudioSourceNode | null = null;
  private micGain: GainNode | null = null;
  private tabGain: GainNode | null = null;
  private silentSink: GainNode | null = null;

  private seq = 0;
  private totalDurationMs = 0;
  private paused = false;
  private active = false;

  get isActive(): boolean {
    return this.active;
  }

  get isPaused(): boolean {
    return this.paused;
  }

  async start(
    mode: AudioSourceMode,
    callbacks: MeetingAudioCallbacks,
  ): Promise<void> {
    if (this.active) {
      await this.stop();
    }

    if (
      typeof window === "undefined" ||
      !navigator.mediaDevices?.getUserMedia ||
      typeof AudioContext === "undefined"
    ) {
      throw new MeetingAudioError(
        "AUDIO_API_UNSUPPORTED",
        "此瀏覽器不支援 WebAudio 或 AudioWorklet 錄音功能，請改用新版 Chrome 或 Edge。",
      );
    }

    let micStream: MediaStream | null = null;
    let displayStream: MediaStream | null = null;

    try {
      try {
        micStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
          video: false,
        });
      } catch (err) {
        const msg =
          err instanceof Error ? err.message : "麥克風權限被拒絕或無法存取";
        throw new MeetingAudioError(
          "AUDIO_MIC_PERMISSION_DENIED",
          `無法開啟麥克風：${msg}`,
        );
      }

      if (mode === "mic_and_tab") {
        if (!isDisplayMediaAudioSupported()) {
          throw new MeetingAudioError(
            "AUDIO_API_UNSUPPORTED",
            "此瀏覽器不支援擷取分頁/系統音訊（getDisplayMedia）。",
          );
        }

        try {
          displayStream = await navigator.mediaDevices.getDisplayMedia({
            audio: true,
            video: true,
          });
        } catch (err) {
          const msg =
            err instanceof Error ? err.message : "分頁/系統音訊分享已取消";
          throw new MeetingAudioError(
            "AUDIO_TAB_PERMISSION_DENIED",
            `未取得分頁音訊權限：${msg}`,
          );
        }

        // Immediately stop and remove unused video tracks per S1.1
        for (const videoTrack of displayStream.getVideoTracks()) {
          try {
            videoTrack.stop();
            displayStream.removeTrack(videoTrack);
          } catch {
            // Ignore track stop errors
          }
        }

        // Fail fast without silent downgrade if user forgot "Share tab audio" (S1.2)
        if (displayStream.getAudioTracks().length < 1) {
          throw new MeetingAudioError(
            "AUDIO_TAB_TRACK_MISSING",
            "未偵測到分頁或系統音訊，請重新分享並務必勾選「同時分享分頁音訊」。",
          );
        }
      }

      const audioCtx = new AudioContext({ latencyHint: "interactive" });
      if (audioCtx.state === "suspended") {
        await audioCtx.resume();
      }

      const workletUrl = resolveWorkletUrl();
      try {
        await audioCtx.audioWorklet.addModule(workletUrl);
      } catch (err) {
        await audioCtx.close().catch(() => undefined);
        const msg = err instanceof Error ? err.message : "AudioWorklet 載入失敗";
        throw new MeetingAudioError(
          "AUDIO_WORKLET_LOAD_FAILED",
          `無法載入音訊降採樣模組 (${workletUrl})：${msg}`,
        );
      }

      const workletNode = new AudioWorkletNode(audioCtx, "pcm16-downsampler", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        channelCount: 1,
        channelCountMode: "explicit",
      });

      const micSource = audioCtx.createMediaStreamSource(micStream);
      const micGain = audioCtx.createGain();
      micGain.gain.value = 1.0;
      micSource.connect(micGain);
      micGain.connect(workletNode);

      let tabSource: MediaStreamAudioSourceNode | null = null;
      let tabGain: GainNode | null = null;
      if (displayStream) {
        tabSource = audioCtx.createMediaStreamSource(displayStream);
        tabGain = audioCtx.createGain();
        tabGain.gain.value = 1.0;
        tabSource.connect(tabGain);
        tabGain.connect(workletNode);
      }

      const silentSink = audioCtx.createGain();
      silentSink.gain.value = 0;
      workletNode.connect(silentSink);
      silentSink.connect(audioCtx.destination);

      this.audioCtx = audioCtx;
      this.workletNode = workletNode;
      this.micStream = micStream;
      this.displayStream = displayStream;
      this.micSource = micSource;
      this.tabSource = tabSource;
      this.micGain = micGain;
      this.tabGain = tabGain;
      this.silentSink = silentSink;
      this.seq = 0;
      this.totalDurationMs = 0;
      this.paused = false;
      this.active = true;

      for (const track of micStream.getAudioTracks()) {
        track.onended = () => {
          if (this.active) {
            callbacks.onTrackEnded?.("mic");
          }
        };
      }
      if (displayStream) {
        for (const track of displayStream.getAudioTracks()) {
          track.onended = () => {
            if (this.active) {
              callbacks.onTrackEnded?.("tab");
            }
          };
        }
      }

      workletNode.port.onmessage = (event) => {
        if (!this.active) return;
        const data = event.data as
          | {
              type?: string;
              pcm16?: ArrayBuffer;
              sampleCount?: number;
              rms?: number;
              peak?: number;
              clipped?: boolean;
            }
          | undefined;
        if (!data || data.type !== "frame" || !(data.pcm16 instanceof ArrayBuffer)) {
          return;
        }
        const sampleCount = data.sampleCount ?? data.pcm16.byteLength / 2;
        const durationMs = Math.round((sampleCount / 16000) * 1000);
        const frameSeq = this.seq;
        this.seq += 1;
        this.totalDurationMs += durationMs;

        const frame: MeetingAudioFrame = {
          seq: frameSeq,
          clientTsMs: Date.now(),
          pcm16: data.pcm16,
          sampleCount,
          durationMs,
          rms: data.rms ?? 0,
          peak: data.peak ?? 0,
          clipped: Boolean(data.clipped),
        };
        callbacks.onFrame(frame);
        callbacks.onTelemetry?.({
          rms: frame.rms,
          peak: frame.peak,
          clipped: frame.clipped,
          totalDurationMs: this.totalDurationMs,
          framesEmitted: this.seq,
        });
      };
    } catch (err) {
      stopStreamTracks(micStream);
      stopStreamTracks(displayStream);
      throw err;
    }
  }

  pause(): void {
    if (!this.active || this.paused) return;
    this.paused = true;
    this.workletNode?.port.postMessage({ type: "pause", paused: true });
  }

  resume(): void {
    if (!this.active || !this.paused) return;
    this.paused = false;
    this.workletNode?.port.postMessage({ type: "pause", paused: false });
  }

  async stop(): Promise<void> {
    this.active = false;
    this.paused = false;

    try {
      this.workletNode?.port.postMessage({ type: "flush" });
    } catch {
      // Ignore closed port
    }

    try {
      this.micSource?.disconnect();
      this.tabSource?.disconnect();
      this.micGain?.disconnect();
      this.tabGain?.disconnect();
      this.workletNode?.disconnect();
      this.silentSink?.disconnect();
    } catch {
      // Ignore disconnect errors
    }

    stopStreamTracks(this.micStream);
    stopStreamTracks(this.displayStream);

    if (this.audioCtx && this.audioCtx.state !== "closed") {
      await this.audioCtx.close().catch(() => undefined);
    }

    this.audioCtx = null;
    this.workletNode = null;
    this.micStream = null;
    this.displayStream = null;
    this.micSource = null;
    this.tabSource = null;
    this.micGain = null;
    this.tabGain = null;
    this.silentSink = null;
  }
}

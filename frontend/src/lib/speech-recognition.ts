interface BrowserSpeechRecognitionAlternative {
  transcript: string;
}

interface BrowserSpeechRecognitionResult {
  isFinal: boolean;
  length: number;
  [index: number]: BrowserSpeechRecognitionAlternative;
}

interface BrowserSpeechRecognitionEvent {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: BrowserSpeechRecognitionResult;
  };
}

interface BrowserSpeechRecognitionErrorEvent {
  error?: string;
}

interface BrowserSpeechRecognitionInstance {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: BrowserSpeechRecognitionEvent) => void) | null;
  onerror: ((event: BrowserSpeechRecognitionErrorEvent) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionCtor = new () => BrowserSpeechRecognitionInstance;

export interface SpeechRecognitionCallbacks {
  onUpdate: (finalText: string, interimText: string) => void;
  onError?: (code: string) => void;
  onEnd?: () => void;
}

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

export function isSpeechRecognitionSupported(): boolean {
  return getSpeechRecognitionCtor() !== null;
}

export class BrowserSpeechRecognizer {
  private instance: BrowserSpeechRecognitionInstance | null = null;
  private committed = "";
  private active = false;

  start(callbacks: SpeechRecognitionCallbacks): boolean {
    this.stop();
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) return false;

    try {
      const rec = new Ctor();
      rec.lang = "zh-TW";
      rec.continuous = true;
      rec.interimResults = true;
      this.committed = "";
      this.active = true;

      rec.onresult = (event) => {
        let finalChunk = "";
        let interimChunk = "";
        for (let i = event.resultIndex; i < event.results.length; i += 1) {
          const res = event.results[i];
          const text = res?.[0]?.transcript ?? "";
          if (res.isFinal) {
            finalChunk += text;
          } else {
            interimChunk += text;
          }
        }
        if (finalChunk) {
          this.committed += finalChunk;
        }
        callbacks.onUpdate(this.committed, interimChunk);
      };

      rec.onerror = (event) => {
        callbacks.onError?.(event?.error ?? "unknown");
      };

      rec.onend = () => {
        this.active = false;
        this.instance = null;
        callbacks.onEnd?.();
      };

      this.instance = rec;
      rec.start();
      return true;
    } catch {
      this.active = false;
      this.instance = null;
      return false;
    }
  }

  stop(): void {
    const rec = this.instance;
    this.instance = null;
    if (!rec) return;
    const wasActive = this.active;
    this.active = false;
    rec.onresult = null;
    rec.onerror = null;
    rec.onend = null;
    if (wasActive) {
      try {
        rec.stop();
      } catch {
        // Ignore browser stop errors when recognition has already ended.
      }
    }
  }
}

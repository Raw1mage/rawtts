import { afterEach, describe, expect, it } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import {
  SLIDE_RUNTIME_CSS,
  applySlideUpdateWithSovereignty,
  buildSandboxedSrcdoc,
  jumpToLatestWithSovereignty,
  selectSlideWithSovereignty,
  type SlideSovereigntyState,
} from "../src/components/SlideStageCanvas";
import {
  MeetingAudioCapturer,
  MeetingAudioError,
  resolveWorkletUrl,
} from "../src/lib/meeting-audio";
import { buildStandaloneDeckHtml } from "../src/lib/slide-exporter";
import type { SlideRecord } from "../src/lib/types";

function makeSlide(id: string, orderIndex: number, overrides: Partial<SlideRecord> = {}): SlideRecord {
  return {
    slide_id: id,
    order_index: orderIndex,
    title: `Slide ${id}`,
    layout_hint: "summary",
    body_html: `<section class="p-6"><h2>${id}</h2></section>`,
    speaker_notes: `Notes for ${id}`,
    revision: 1,
    updated_at: "2026-12-21T00:00:00Z",
    ...overrides,
  };
}

describe("TV-01: MeetingAudioCapturer dual-source capture and worklet URL", () => {
  const origWindow = globalThis.window;
  const origNavigator = globalThis.navigator;
  const origAudioContext = globalThis.AudioContext;
  const origAudioWorkletNode = globalThis.AudioWorkletNode;
  const origBasePath = process.env.NEXT_PUBLIC_BASE_PATH;

  afterEach(() => {
    (globalThis as unknown as { window?: unknown }).window = origWindow;
    (globalThis as unknown as { navigator?: unknown }).navigator = origNavigator;
    (globalThis as unknown as { AudioContext?: unknown }).AudioContext = origAudioContext;
    (globalThis as unknown as { AudioWorkletNode?: unknown }).AudioWorkletNode = origAudioWorkletNode;
    if (origBasePath === undefined) {
      delete process.env.NEXT_PUBLIC_BASE_PATH;
    } else {
      process.env.NEXT_PUBLIC_BASE_PATH = origBasePath;
    }
  });

  it("resolveWorkletUrl respects NEXT_PUBLIC_BASE_PATH", () => {
    process.env.NEXT_PUBLIC_BASE_PATH = "/rawtts";
    expect(resolveWorkletUrl()).toBe("/rawtts/worklets/pcm16-downsampler.js");

    process.env.NEXT_PUBLIC_BASE_PATH = "";
    expect(resolveWorkletUrl()).toBe("/worklets/pcm16-downsampler.js");
  });

  it("rejects mic_and_tab with AUDIO_TAB_TRACK_MISSING and stops video + mic tracks when tab audio is missing", async () => {
    let micStopped = false;
    let videoStopped = false;
    let videoRemoved = false;

    const micTrack = {
      kind: "audio",
      onended: null as null | (() => void),
      stop: () => {
        micStopped = true;
      },
    };
    const videoTrack = {
      kind: "video",
      onended: null as null | (() => void),
      stop: () => {
        videoStopped = true;
      },
    };

    const micStream = {
      getTracks: () => [micTrack],
      getAudioTracks: () => [micTrack],
      getVideoTracks: () => [],
    };
    const displayStream = {
      getTracks: () => [videoTrack],
      getAudioTracks: () => [],
      getVideoTracks: () => [videoTrack],
      removeTrack: (t: unknown) => {
        if (t === videoTrack) videoRemoved = true;
      },
    };

    (globalThis as unknown as { window: unknown }).window = {};
    (globalThis as unknown as { navigator: unknown }).navigator = {
      mediaDevices: {
        getUserMedia: async () => micStream,
        getDisplayMedia: async () => displayStream,
      },
    };
    (globalThis as unknown as { AudioContext: unknown }).AudioContext = class {};

    const capturer = new MeetingAudioCapturer();
    let caught: unknown = null;
    try {
      await capturer.start("mic_and_tab", { onFrame: () => {} });
    } catch (err) {
      caught = err;
    }

    expect(caught).toBeInstanceOf(MeetingAudioError);
    expect((caught as MeetingAudioError).code).toBe("AUDIO_TAB_TRACK_MISSING");
    expect(videoStopped).toBe(true);
    expect(videoRemoved).toBe(true);
    expect(micStopped).toBe(true);
    expect(capturer.isActive).toBe(false);
  });

  it("TV-01 with_audio: stops video track, mixes mic+tab, downsamples 48kHz->16kHz mono to 6400-byte frames via real worklet, and stops tracks on stop()", async () => {
    let micStopped = false;
    let videoStopped = false;
    let videoRemoved = false;
    let tabAudioStopped = false;

    const micTrack = { kind: "audio", onended: null as null | (() => void), stop: () => { micStopped = true; } };
    const videoTrack = { kind: "video", onended: null as null | (() => void), stop: () => { videoStopped = true; } };
    const tabAudioTrack = { kind: "audio", onended: null as null | (() => void), stop: () => { tabAudioStopped = true; } };

    const micStream = { getTracks: () => [micTrack], getAudioTracks: () => [micTrack], getVideoTracks: () => [] };
    const displayStream = {
      getTracks: () => [videoTrack, tabAudioTrack],
      getAudioTracks: () => [tabAudioTrack],
      getVideoTracks: () => [videoTrack],
      removeTrack: (t: unknown) => { if (t === videoTrack) videoRemoved = true; },
    };

    // Load and instantiate the REAL pcm16-downsampler.js AudioWorkletProcessor at 48kHz
    const workletPath = join(import.meta.dir, "..", "public", "worklets", "pcm16-downsampler.js");
    const workletSrc = readFileSync(workletPath, "utf-8");
    let RegisteredProcessorCtor: (new () => { port: { onmessage: ((e: { data: unknown }) => void) | null }; process: (inputs: Float32Array[][]) => boolean }) | null = null;
    class MockAudioWorkletProcessor {
      port = {
        onmessage: null as ((e: { data: unknown }) => void) | null,
        postMessage: (_msg: unknown) => {},
      };
    }
    const registerProcessor = (name: string, ctor: typeof RegisteredProcessorCtor) => {
      if (name === "pcm16-downsampler") RegisteredProcessorCtor = ctor;
    };
    const instantiateWorklet = new Function("AudioWorkletProcessor", "registerProcessor", "sampleRate", `${workletSrc}\nreturn true;`);
    instantiateWorklet(MockAudioWorkletProcessor, registerProcessor, 48000);
    expect(RegisteredProcessorCtor).not.toBeNull();

    const processor = new RegisteredProcessorCtor!();
    const connections: Array<{ from: string; to: string }> = [];
    let workletNodeOptions: Record<string, unknown> | null = null;
    let workletPortOnMessage: ((e: { data: unknown }) => void) | null = null;
    let addedModuleUrl = "";
    let ctxClosed = false;

    const makeNode = (label: string) => ({
      label,
      gain: { value: 1 },
      connect: (target: { label?: string }) => {
        connections.push({ from: label, to: target.label ?? "unknown" });
      },
      disconnect: () => {},
    });

    (globalThis as unknown as { window: unknown }).window = {};
    (globalThis as unknown as { navigator: unknown }).navigator = {
      mediaDevices: {
        getUserMedia: async () => micStream,
        getDisplayMedia: async () => displayStream,
      },
    };
    (globalThis as unknown as { AudioContext: unknown }).AudioContext = class {
      state = "running";
      destination = { label: "destination" };
      audioWorklet = {
        addModule: async (url: string) => { addedModuleUrl = url; },
      };
      createMediaStreamSource(stream: unknown) {
        return makeNode(stream === micStream ? "micSource" : "tabSource");
      }
      createGain() {
        const gainCount = connections.filter((c) => c.from.endsWith("Source")).length;
        return makeNode(gainCount === 0 ? "micGain" : gainCount === 1 ? "tabGain" : "silentSink");
      }
      async close() { ctxClosed = true; this.state = "closed"; }
    };
    (globalThis as unknown as { AudioWorkletNode: unknown }).AudioWorkletNode = class {
      label = "workletNode";
      port = {
        set onmessage(fn: ((e: { data: unknown }) => void) | null) { workletPortOnMessage = fn; },
        get onmessage() { return workletPortOnMessage; },
        postMessage: (msg: unknown) => { processor.port.onmessage?.({ data: msg }); },
      };
      constructor(_ctx: unknown, _name: string, opts: Record<string, unknown>) {
        workletNodeOptions = opts;
      }
      connect(target: { label?: string }) { connections.push({ from: "workletNode", to: target.label ?? "unknown" }); }
      disconnect() {}
    };

    const emittedFrames: Array<{ seq: number; sampleCount: number; durationMs: number; byteLength: number }> = [];
    const capturer = new MeetingAudioCapturer();
    await capturer.start("mic_and_tab", {
      onFrame: (f) => emittedFrames.push({ seq: f.seq, sampleCount: f.sampleCount, durationMs: f.durationMs, byteLength: f.pcm16.byteLength }),
    });

    // Video track stopped immediately; mic & tab audio remain live; both sources connect to mixer/worklet
    expect(videoStopped).toBe(true);
    expect(videoRemoved).toBe(true);
    expect(micStopped).toBe(false);
    expect(tabAudioStopped).toBe(false);
    expect(addedModuleUrl).toContain("/worklets/pcm16-downsampler.js");
    expect(workletNodeOptions?.channelCount).toBe(1);
    expect(connections.some((c) => c.from === "micSource" && c.to === "micGain")).toBe(true);
    expect(connections.some((c) => c.from === "micGain" && c.to === "workletNode")).toBe(true);
    expect(connections.some((c) => c.from === "tabSource" && c.to === "tabGain")).toBe(true);
    expect(connections.some((c) => c.from === "tabGain" && c.to === "workletNode")).toBe(true);

    // Bridge real processor.port.postMessage -> AudioWorkletNode.port.onmessage and feed 200ms @ 48kHz (9600 samples)
    processor.port.postMessage = (msg: unknown) => { workletPortOnMessage?.({ data: msg }); };
    const input48k = new Float32Array(9600);
    for (let i = 0; i < input48k.length; i += 1) {
      input48k[i] = Math.sin((2 * Math.PI * 440 * i) / 48000) * 0.25;
    }
    processor.process([[input48k]]);

    expect(emittedFrames.length).toBe(1);
    expect(emittedFrames[0]).toEqual({
      seq: 0,
      sampleCount: 3200,
      durationMs: 200,
      byteLength: 6400,
    });

    await capturer.stop();
    expect(micStopped).toBe(true);
    expect(tabAudioStopped).toBe(true);
    expect(ctxClosed).toBe(true);
    expect(capturer.isActive).toBe(false);
  });
});

describe("TV-10: SlideStageCanvas zero-script iframe sandbox and CSP", () => {
  it("buildSandboxedSrcdoc enforces strict CSP, local CSS only, and escapes title/layout_hint", () => {
    const malicious = makeSlide("s1", 0, {
      title: 'Arch <script>alert("xss")</script>',
      layout_hint: 'card" onclick="evil()',
      body_html: '<section class="p-8"><h1>Architecture</h1></section>',
    });

    const html = buildSandboxedSrcdoc(malicious, 0, 1);

    expect(html).toContain('http-equiv="Content-Security-Policy"');
    expect(html).toContain("default-src 'none'");
    expect(html).toContain("script-src 'none'");
    expect(html).toContain("connect-src 'none'");
    expect(html).toContain(SLIDE_RUNTIME_CSS);
    expect(html).not.toMatch(/https?:\/\//i);
    expect(html).toContain("Arch &lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;");
    expect(html).toContain("card&quot; onclick=&quot;evil()");
    expect(html).not.toContain("<script>alert");
  });

  it("SlideStageCanvas.tsx iframe uses sandbox='' and referrerPolicy='no-referrer' with no allow-same-origin", () => {
    const srcPath = join(import.meta.dir, "..", "src", "components", "SlideStageCanvas.tsx");
    const source = readFileSync(srcPath, "utf-8");

    expect(source).toContain('sandbox=""');
    expect(source).toContain('referrerPolicy="no-referrer"');
    expect(source).not.toContain("allow-same-origin");
    expect(source).not.toContain("allow-scripts");
  });
});

describe("TV-11: Auto-follow slide sovereignty reducer", () => {
  it("advances to latest when autoFollow=true, pauses when selecting earlier slide, and preserves viewport on incoming SSE update", () => {
    let state: SlideSovereigntyState = {
      slides: [makeSlide("s1", 0), makeSlide("s2", 1), makeSlide("s3", 2)],
      selectedIndex: 2,
      autoFollow: true,
      hasUnseenLatest: false,
    };

    // User clicks earlier slide s1 (index 0) -> autoFollow pauses
    state = selectSlideWithSovereignty(state, 0);
    expect(state.selectedIndex).toBe(0);
    expect(state.autoFollow).toBe(false);

    // Incoming SSE slide s4 arrives -> user stays on s1 (index 0), unseen badge shown
    state = applySlideUpdateWithSovereignty(state, [makeSlide("s4", 3)]);
    expect(state.slides.map((s) => s.slide_id)).toEqual(["s1", "s2", "s3", "s4"]);
    expect(state.selectedIndex).toBe(0);
    expect(state.slides[state.selectedIndex]?.slide_id).toBe("s1");
    expect(state.autoFollow).toBe(false);
    expect(state.hasUnseenLatest).toBe(true);

    // User clicks "跳至最新" -> autoFollow resumes and jumps to s4 (index 3)
    state = jumpToLatestWithSovereignty(state);
    expect(state.autoFollow).toBe(true);
    expect(state.selectedIndex).toBe(3);
    expect(state.slides[state.selectedIndex]?.slide_id).toBe("s4");
    expect(state.hasUnseenLatest).toBe(false);

    // Incoming SSE slide s5 arrives while autoFollow=true -> advances to s5 (index 4)
    state = applySlideUpdateWithSovereignty(state, [makeSlide("s5", 4)]);
    expect(state.selectedIndex).toBe(4);
    expect(state.slides[state.selectedIndex]?.slide_id).toBe("s5");
    expect(state.hasUnseenLatest).toBe(false);
  });
});

describe("TV-12: Standalone offline HTML presentation export", () => {
  it("bundles local CSS, ArrowLeft/ArrowRight nav, @media print 1280x720 landscape, escaped metadata, and zero external URLs", () => {
    const slides = [
      makeSlide("s1", 0, { speaker_notes: "Note <script>bad()</script>" }),
      makeSlide("s2", 1),
      makeSlide("s3", 2),
    ];

    const html = buildStandaloneDeckHtml('Q4 Review <script>xss()</script>', slides);

    expect(html.startsWith("<!DOCTYPE html>")).toBe(true);
    expect(html).toContain("@media print");
    expect(html).toContain("size:1280px 720px landscape");
    expect(html).toContain("ArrowLeft");
    expect(html).toContain("ArrowRight");
    expect(html).toContain("Q4 Review &lt;script&gt;xss()&lt;/script&gt;");
    expect(html).toContain("Note &lt;script&gt;bad()&lt;/script&gt;");
    expect(html).not.toContain("<script>xss");
    expect(html).not.toContain("<script>bad");
    expect(html).not.toMatch(/https?:\/\//i);

    const sectionMatches = html.match(/<section class="deck-slide/g) ?? [];
    expect(sectionMatches.length).toBe(3);
  });
});

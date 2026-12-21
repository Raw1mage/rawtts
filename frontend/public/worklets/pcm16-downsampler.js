/**
 * Same-origin AudioWorkletProcessor that downsamples incoming WebAudio float32
 * frames from AudioWorkletGlobalScope `sampleRate` to 16 kHz mono signed 16-bit
 * little-endian PCM (PCM16), emitting fixed 200 ms frames (3,200 samples = 6,400 bytes).
 */
class Pcm16DownsamplerProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.frameSamples = 3200; // 200 ms at 16 kHz
    this.paused = false;
    this.phase = 0;
    this.prevSample = 0;
    this.hasPrev = false;
    this.ring = new Int16Array(this.frameSamples);
    this.ringOffset = 0;
    this.sumSq = 0;
    this.peak = 0;
    this.clipped = false;

    this.port.onmessage = (event) => {
      const msg = event.data;
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "pause") {
        this.paused = Boolean(msg.paused);
      } else if (msg.type === "flush") {
        this.flushPartial();
      }
    };
  }

  emitFrame(sampleCount) {
    if (sampleCount <= 0) return;
    const out = this.ring.slice(0, sampleCount);
    const rms = Math.sqrt(this.sumSq / sampleCount);
    const peak = this.peak;
    const clipped = this.clipped;
    this.ringOffset = 0;
    this.sumSq = 0;
    this.peak = 0;
    this.clipped = false;
    this.port.postMessage(
      {
        type: "frame",
        pcm16: out.buffer,
        sampleCount,
        rms,
        peak,
        clipped,
      },
      [out.buffer],
    );
  }

  flushPartial() {
    if (this.ringOffset > 0) {
      this.emitFrame(this.ringOffset);
    }
  }

  process(inputs) {
    if (this.paused) {
      return true;
    }
    const input = inputs[0];
    if (!input || input.length === 0 || !input[0] || input[0].length === 0) {
      return true;
    }

    const channelCount = input.length;
    const frameLen = input[0].length;
    const ratio = sampleRate / this.targetRate;

    for (let i = 0; i < frameLen; i += 1) {
      let mono = 0;
      for (let ch = 0; ch < channelCount; ch += 1) {
        mono += input[ch][i] || 0;
      }
      if (channelCount > 1) {
        mono /= channelCount;
      }

      if (!this.hasPrev) {
        this.prevSample = mono;
        this.hasPrev = true;
      }

      while (this.phase < 1.0) {
        const interp = this.prevSample + (mono - this.prevSample) * this.phase;
        const clamped = Math.max(-1, Math.min(1, interp));
        const absVal = Math.abs(clamped);
        if (absVal > this.peak) this.peak = absVal;
        if (absVal >= 0.99) this.clipped = true;
        this.sumSq += clamped * clamped;

        const s16 = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
        this.ring[this.ringOffset] = Math.max(-32768, Math.min(32767, s16));
        this.ringOffset += 1;

        if (this.ringOffset >= this.frameSamples) {
          this.emitFrame(this.frameSamples);
        }
        this.phase += ratio;
      }

      this.phase -= 1.0;
      this.prevSample = mono;
    }

    return true;
  }
}

registerProcessor("pcm16-downsampler", Pcm16DownsamplerProcessor);

export interface LiveAudioTelemetry {
  rmsDbfs: number;
  peakDbfs: number;
  noiseFloorDbfs: number;
  snrDb: number;
  clipping: boolean;
  durationSec: number;
  waveform: number[];
}

const WAVEFORM_BINS = 40;

function computeFrameWaveform(samples: Float32Array, bins = WAVEFORM_BINS): number[] {
  const out = new Array<number>(bins).fill(0);
  if (samples.length === 0) return out;
  const step = Math.max(1, Math.floor(samples.length / bins));
  for (let b = 0; b < bins; b += 1) {
    const start = b * step;
    const end = b === bins - 1 ? samples.length : Math.min(samples.length, start + step);
    let peak = 0;
    for (let i = start; i < end; i += 1) {
      const abs = Math.abs(samples[i]);
      if (abs > peak) peak = abs;
    }
    const normalized = Math.min(1, Math.pow(peak * 3.2, 0.72));
    out[b] = Number(normalized.toFixed(3));
  }
  return out;
}

function computeChunksWaveform(chunks: Float32Array[], bins = WAVEFORM_BINS): number[] {
  let total = 0;
  for (const c of chunks) total += c.length;
  if (total === 0) return new Array<number>(bins).fill(0);
  const out = new Array<number>(bins).fill(0);
  const binSize = Math.max(1, Math.floor(total / bins));
  let globalIdx = 0;
  for (const c of chunks) {
    for (let i = 0; i < c.length; i += 1) {
      const b = Math.min(bins - 1, Math.floor(globalIdx / binSize));
      const abs = Math.abs(c[i]);
      if (abs > out[b]) out[b] = abs;
      globalIdx += 1;
    }
  }
  for (let b = 0; b < bins; b += 1) {
    out[b] = Number(Math.min(1, Math.pow(out[b] * 3.2, 0.72)).toFixed(3));
  }
  return out;
}

export interface RecordedWav {
  blob: Blob;
  url: string;
  metrics: LiveAudioTelemetry;
}

function clampDbfs(linear: number): number {
  if (linear <= 1e-6) return -96;
  return Math.max(-96, 20 * Math.log10(linear));
}

export function encodePcm16Wav(
  chunks: Float32Array[],
  sampleRate: number,
): Blob {
  let totalLength = 0;
  for (const chunk of chunks) {
    totalLength += chunk.length;
  }

  const buffer = new ArrayBuffer(44 + totalLength * 2);
  const view = new DataView(buffer);

  const writeStr = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + totalLength * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // Byte rate
  view.setUint16(32, 2, true); // Block align
  view.setUint16(34, 16, true); // Bits per sample
  writeStr(36, "data");
  view.setUint32(40, totalLength * 2, true);

  let offset = 44;
  for (const chunk of chunks) {
    for (let i = 0; i < chunk.length; i += 1) {
      const clamped = Math.max(-1, Math.min(1, chunk[i]));
      const int16 = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
      view.setInt16(offset, int16, true);
      offset += 2;
    }
  }

  return new Blob([buffer], { type: "audio/wav" });
}

export class WebAudioWavRecorder {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private chunks: Float32Array[] = [];
  private sampleRate = 16000;
  private startedAt = 0;
  private noiseFloorDbfs = -52;
  private peakLinearMax = 0;
  private clippedEver = false;
  private frameRmsHistory: number[] = [];

  async start(onTelemetry: (t: LiveAudioTelemetry) => void): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("此瀏覽器不支援麥克風錄音，請改用上傳 .wav 檔案。");
    }

    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
      },
    });

    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext })
        .webkitAudioContext;
    this.ctx = new AudioCtx();
    this.sampleRate = this.ctx.sampleRate;
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.processor = this.ctx.createScriptProcessor(2048, 1, 1);
    this.chunks = [];
    this.frameRmsHistory = [];
    this.startedAt = performance.now();
    this.noiseFloorDbfs = -52;
    this.peakLinearMax = 0;
    this.clippedEver = false;

    this.processor.onaudioprocess = (event) => {
      const input = event.inputBuffer.getChannelData(0);
      const copy = new Float32Array(input.length);
      copy.set(input);
      this.chunks.push(copy);

      let sumSq = 0;
      let peak = 0;
      for (let i = 0; i < copy.length; i += 1) {
        const abs = Math.abs(copy[i]);
        if (abs > peak) peak = abs;
        sumSq += copy[i] * copy[i];
      }
      const rms = Math.sqrt(sumSq / copy.length);
      const rmsDbfs = clampDbfs(rms);
      const peakDbfs = clampDbfs(peak);

      if (peak > this.peakLinearMax) this.peakLinearMax = peak;
      if (peak >= 0.99) this.clippedEver = true;

      this.frameRmsHistory.push(rmsDbfs);
      if (this.frameRmsHistory.length > 8) {
        const sorted = [...this.frameRmsHistory].sort((a, b) => a - b);
        const idx = Math.max(0, Math.floor(sorted.length * 0.15));
        this.noiseFloorDbfs = sorted[idx];
      } else {
        this.noiseFloorDbfs = Math.min(this.noiseFloorDbfs, rmsDbfs);
      }

      const snrDb = Math.max(0, rmsDbfs - this.noiseFloorDbfs);
      const durationSec = (performance.now() - this.startedAt) / 1000;

      onTelemetry({
        rmsDbfs: Number(rmsDbfs.toFixed(1)),
        peakDbfs: Number(peakDbfs.toFixed(1)),
        noiseFloorDbfs: Number(this.noiseFloorDbfs.toFixed(1)),
        snrDb: Number(snrDb.toFixed(1)),
        clipping: peak >= 0.99,
        durationSec: Number(durationSec.toFixed(2)),
        waveform: computeFrameWaveform(copy),
      });
    };

    this.source.connect(this.processor);
    this.processor.connect(this.ctx.destination);
  }

  async stop(): Promise<RecordedWav> {
    if (this.processor) {
      this.processor.disconnect();
      this.processor.onaudioprocess = null;
      this.processor = null;
    }
    if (this.source) {
      this.source.disconnect();
      this.source = null;
    }
    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        track.stop();
      }
      this.stream = null;
    }
    if (this.ctx) {
      await this.ctx.close();
      this.ctx = null;
    }

    const blob = encodePcm16Wav(this.chunks, this.sampleRate);
    const url = URL.createObjectURL(blob);

    let totalSamples = 0;
    let totalSumSq = 0;
    for (const chunk of this.chunks) {
      totalSamples += chunk.length;
      for (let i = 0; i < chunk.length; i += 1) {
        totalSumSq += chunk[i] * chunk[i];
      }
    }
    const overallRms =
      totalSamples > 0 ? Math.sqrt(totalSumSq / totalSamples) : 0;
    const rmsDbfs = clampDbfs(overallRms);
    const peakDbfs = clampDbfs(this.peakLinearMax);
    const snrDb = Math.max(0, rmsDbfs - this.noiseFloorDbfs);
    const durationSec = totalSamples / this.sampleRate;

    return {
      blob,
      url,
      metrics: {
        rmsDbfs: Number(rmsDbfs.toFixed(1)),
        peakDbfs: Number(peakDbfs.toFixed(1)),
        noiseFloorDbfs: Number(this.noiseFloorDbfs.toFixed(1)),
        snrDb: Number(snrDb.toFixed(1)),
        clipping: this.clippedEver,
        durationSec: Number(durationSec.toFixed(2)),
        waveform: computeChunksWaveform(this.chunks),
      },
    };
  }
}

export async function inspectWavFile(file: File): Promise<RecordedWav> {
  const buf = await file.arrayBuffer();
  if (buf.byteLength < 44) {
    throw new Error("WAV 檔案過小或格式無效。");
  }
  const view = new DataView(buf);
  const riff = String.fromCharCode(
    view.getUint8(0),
    view.getUint8(1),
    view.getUint8(2),
    view.getUint8(3),
  );
  const wave = String.fromCharCode(
    view.getUint8(8),
    view.getUint8(9),
    view.getUint8(10),
    view.getUint8(11),
  );
  if (riff !== "RIFF" || wave !== "WAVE") {
    throw new Error("僅支援 RIFF/WAVE (.wav) 格式檔案。");
  }

  const sampleRate = view.getUint32(24, true) || 16000;
  const bitsPerSample = view.getUint16(34, true) || 16;
  const channels = view.getUint16(22, true) || 1;
  const byteDepth = Math.max(1, bitsPerSample / 8);
  const dataBytes = Math.max(0, buf.byteLength - 44);
  const durationSec = dataBytes / (sampleRate * channels * byteDepth);

  let peak = 0;
  let sumSq = 0;
  let count = 0;
  if (bitsPerSample === 16) {
    const step = Math.max(1, Math.floor((dataBytes / 2) / 16000));
    for (let off = 44; off + 1 < buf.byteLength; off += 2 * step) {
      const sample = view.getInt16(off, true) / 32768;
      const abs = Math.abs(sample);
      if (abs > peak) peak = abs;
      sumSq += sample * sample;
      count += 1;
    }
  }
  const rms = count > 0 ? Math.sqrt(sumSq / count) : 0.05;
  const rmsDbfs = clampDbfs(rms);
  const peakDbfs = clampDbfs(peak || 0.25);

  return {
    blob: file,
    url: URL.createObjectURL(file),
    metrics: {
      rmsDbfs: Number(rmsDbfs.toFixed(1)),
      peakDbfs: Number(peakDbfs.toFixed(1)),
      noiseFloorDbfs: -52,
      snrDb: Number(Math.max(0, rmsDbfs - -52).toFixed(1)),
      clipping: peak >= 0.99,
      durationSec: Number(durationSec.toFixed(2)),
      waveform: new Array<number>(WAVEFORM_BINS).fill(0),
    },
  };
}

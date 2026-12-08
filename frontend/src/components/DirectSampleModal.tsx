"use client";

import React, { useEffect, useRef, useState } from "react";
import { formatAudioApiError, uploadVoiceSample } from "@/lib/api";
import type { VoiceProfile } from "@/lib/types";
import {
  inspectWavFile,
  type LiveAudioTelemetry,
  WebAudioWavRecorder,
} from "@/lib/wav-recorder";

export const DEFAULT_TRAINING_SCRIPT_LINES: string[] = [
  "大家好，今天是星期三，氣溫大約二十四度，非常適合在安靜的室內測試麥克風與語音品質。",
  "我們正在測試 RawTTS 的 Voice Cloning 系統，支援 API 串接、即時 SSE 串流，以及簡報批次輸出。",
  "請保持自然、穩定的說話速度，不要太快也不要太慢；如果有需要，可以在句尾稍微停頓半秒鐘。",
];

interface DirectSampleModalProps {
  voice: VoiceProfile;
  tenantId: string;
  onClose: () => void;
  onUploaded: (voice: VoiceProfile) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

export function DirectSampleModal({
  voice,
  tenantId,
  onClose,
  onUploaded,
  onNotify,
}: DirectSampleModalProps) {
  const [mode, setMode] = useState<"record" | "upload">("record");
  const [transcript, setTranscript] = useState(
    voice.ref_transcript?.trim() || DEFAULT_TRAINING_SCRIPT_LINES.join(" "),
  );
  const [recording, setRecording] = useState(false);
  const [telemetry, setTelemetry] = useState<LiveAudioTelemetry>({
    durationSec: 0,
    peakDbfs: -96,
    rmsDbfs: -96,
    noiseFloorDbfs: -96,
    snrDb: 0,
    clipping: false,
  });
  const [audioBlob, setAudioBlob] = useState<Blob | null>(null);
  const [audioLabel, setAudioLabel] = useState<string>("");
  const [audioDurationSec, setAudioDurationSec] = useState<number | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const recorderRef = useRef<WebAudioWavRecorder | null>(null);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      if (recorderRef.current) {
        void recorderRef.current.stop().catch(() => {});
        recorderRef.current = null;
      }
    };
  }, [previewUrl]);

  function setSampleBlob(
    blob: Blob,
    label: string,
    durationSec: number | null,
  ) {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    setAudioBlob(blob);
    setAudioLabel(label);
    setAudioDurationSec(durationSec);
    setPreviewUrl(URL.createObjectURL(blob));
    setErrorMsg(null);
  }

  async function handleStartRecord() {
    setErrorMsg(null);
    const recorder = new WebAudioWavRecorder();
    recorderRef.current = recorder;
    try {
      await recorder.start((t) => setTelemetry(t));
      setRecording(true);
    } catch (err) {
      recorderRef.current = null;
      setErrorMsg(
        err instanceof Error ? err.message : "無法啟動麥克風錄音",
      );
    }
  }

  async function handleStopRecord() {
    const recorder = recorderRef.current;
    if (!recorder) return;
    try {
      const recorded = await recorder.stop();
      setSampleBlob(
        recorded.blob,
        `麥克風錄音 · ${recorded.metrics.durationSec.toFixed(1)}s`,
        recorded.metrics.durationSec,
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "停止錄音失敗");
    } finally {
      recorderRef.current = null;
      setRecording(false);
    }
  }

  async function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const inspected = await inspectWavFile(file);
      setSampleBlob(
        file,
        `${file.name} (${inspected.metrics.durationSec.toFixed(1)}s · ${(file.size / 1024).toFixed(0)} KB)`,
        inspected.metrics.durationSec,
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "WAV 檔案格式無效");
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!audioBlob || audioBlob.size < 44) {
      setErrorMsg("請先錄音或選擇一個有效的 .wav 音檔。");
      return;
    }
    if (!transcript.trim()) {
      setErrorMsg("請填入對應的朗讀文稿（逐字稿）。");
      return;
    }
    if (
      audioDurationSec !== null &&
      (audioDurationSec < 5.0 || audioDurationSec > 30.0)
    ) {
      setErrorMsg(
        `音檔長度為 ${audioDurationSec.toFixed(1)} 秒，需介於 5.0–30.0 秒之間。`,
      );
      return;
    }

    setSubmitting(true);
    setErrorMsg(null);
    try {
      const res = await uploadVoiceSample(
        voice.voice_id,
        {
          referenceAudio: audioBlob,
          refTranscript: transcript.trim(),
        },
        tenantId,
      );
      onNotify(
        `已完成音質檢核（${res.metrics.duration_sec.toFixed(1)}s, SNR ${res.metrics.snr_db.toFixed(1)} dB, ${res.metrics.lufs.toFixed(1)} LUFS）`,
      );
      onUploaded(res.voice);
      onClose();
    } catch (err) {
      const msg = formatAudioApiError(err, "音檔上傳失敗");
      setErrorMsg(msg);
      onNotify(msg, true);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="modal-backdrop"
      onClick={() => {
        if (!recording && !submitting) onClose();
      }}
    >
      <div
        className="modal-panel modal-panel-wide"
        style={{ maxHeight: "90dvh", overflowY: "auto" }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="錄音與音檔上傳"
      >
        <div className="modal-head">
          <span>錄音 / 上傳音檔 — {voice.display_name}</span>
          <button
            type="button"
            className="action-btn"
            disabled={recording || submitting}
            onClick={onClose}
          >
            關閉
          </button>
        </div>

        <form className="modal-body" onSubmit={(e) => void handleSubmit(e)}>
          <div className="field">
            <span className="field-label">
              最佳語音訓練用稿（建議安靜環境朗讀 10–20 秒，涵蓋國語四聲與中英混讀）
            </span>
            <div
              style={{
                border: "1px solid var(--border)",
                background: "var(--bg)",
                padding: "12px 14px",
                lineHeight: 1.65,
                fontSize: 15,
              }}
            >
              {DEFAULT_TRAINING_SCRIPT_LINES.map((line, i) => (
                <div key={i} style={{ marginBottom: i < 2 ? 6 : 0 }}>
                  {i + 1}. {line}
                </div>
              ))}
            </div>
            <label className="field">
              <span className="field-label">實際唸出的逐字稿（可微調）</span>
              <textarea
                className="textarea-ctrl textarea-script"
                rows={6}
                value={transcript}
                onChange={(e) => setTranscript(e.target.value)}
                required
              />
            </label>
          </div>

          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 4 }}>
            <button
              type="button"
              className={`action-btn ${mode === "record" ? "action-btn-primary" : ""}`}
              disabled={recording}
              onClick={() => setMode("record")}
            >
              麥克風直接錄音
            </button>
            <button
              type="button"
              className={`action-btn ${mode === "upload" ? "action-btn-primary" : ""}`}
              disabled={recording}
              onClick={() => setMode("upload")}
            >
              上傳現有 .wav 音檔
            </button>
          </div>

          {mode === "record" ? (
            <div
              style={{
                border: "1px solid var(--border)",
                padding: 12,
                background: "var(--surface-2)",
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 12,
                  flexWrap: "wrap",
                }}
              >
                {!recording ? (
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    onClick={() => void handleStartRecord()}
                  >
                    開始錄音
                  </button>
                ) : (
                  <button
                    type="button"
                    className="action-btn action-btn-danger"
                    onClick={() => void handleStopRecord()}
                  >
                    停止錄音 ({telemetry.durationSec.toFixed(1)}s)
                  </button>
                )}

                <span className="cell-subline">
                  {recording
                    ? `錄音中 ${telemetry.durationSec.toFixed(1)}s${telemetry.durationSec < 5 ? " (需 ≥ 5s)" : telemetry.durationSec > 30 ? " (超過 30s!)" : ""} · 峰值 ${telemetry.peakDbfs.toFixed(1)} dBFS${telemetry.clipping ? " (過大爆音!)" : ""}`
                    : "建議 5–30 秒（前後保留約 1 秒安靜停頓）、距離麥克風 15–20 cm"}
                </span>
              </div>
            </div>
          ) : (
            <div
              style={{
                border: "1px solid var(--border)",
                padding: 12,
                background: "var(--surface-2)",
              }}
            >
              <label className="field">
                <span className="field-label">
                  選擇 WAV 音檔（16/24-bit PCM WAV、取樣率 ≥ 16kHz、長度 5–30 秒）
                </span>
                <input
                  type="file"
                  accept=".wav,audio/wav"
                  onChange={(e) => void handleFileChange(e)}
                />
              </label>
            </div>
          )}

          {previewUrl && (
            <div className="field" style={{ gap: 6 }}>
              <span className="field-label">已就緒音訊：{audioLabel}</span>
              <audio controls src={previewUrl} style={{ width: "100%" }} />
              {audioDurationSec !== null &&
                (audioDurationSec < 5.0 || audioDurationSec > 30.0) && (
                  <span style={{ fontSize: 12, color: "var(--warn)" }}>
                    目前音訊長度為 {audioDurationSec.toFixed(1)} 秒，需介於 5.0–30.0 秒才可通過檢核。
                  </span>
                )}
            </div>
          )}

          {errorMsg && (
            <div
              style={{
                color: "var(--err)",
                fontSize: 13,
                padding: "8px 10px",
                border: "1px solid var(--err)",
              }}
            >
              {errorMsg}
            </div>
          )}

          <div
            style={{
              display: "flex",
              justifyContent: "flex-end",
              gap: 8,
              marginTop: 4,
            }}
          >
            <button
              type="button"
              className="action-btn"
              disabled={recording || submitting}
              onClick={onClose}
            >
              取消
            </button>
            <button
              type="submit"
              className="action-btn action-btn-primary"
              disabled={!audioBlob || recording || submitting}
            >
              {submitting ? "音質檢核與上傳中..." : "送出音訊並啟用聲線"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

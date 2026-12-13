"use client";

import React, { useState } from "react";
import { formatAudioApiError, uploadVoiceSample } from "@/lib/api";
import type { VoiceProfile } from "@/lib/types";
import type { LiveAudioTelemetry } from "@/lib/wav-recorder";

export const DEFAULT_TRAINING_SCRIPT_LINES: string[] = [
  "大家好，今天是星期三，氣溫大約二十四度，非常適合在安靜的室內測試麥克風與語音品質。",
  "我們正在測試 RawTTS 的 Voice Cloning 系統，支援 API 串接、即時 SSE 串流，以及簡報批次輸出。",
  "請保持自然、穩定的說話速度，不要太快也不要太慢；如果有需要，可以在句尾稍微停頓半秒鐘。",
];

export const DEFAULT_TRAINING_SCRIPT_TEXT =
  DEFAULT_TRAINING_SCRIPT_LINES.join(" ");

interface SingleFileUploadTabProps {
  voice: VoiceProfile;
  tenantId: string;
  recording: boolean;
  submitting: boolean;
  telemetry: LiveAudioTelemetry;
  audioBlob: Blob | null;
  audioLabel: string;
  previewUrl: string | null;
  errorMsg: string | null;
  onSetSubmitting: (busy: boolean) => void;
  onSetError: (msg: string | null) => void;
  onStartRecord: () => Promise<void>;
  onStopRecord: () => Promise<void>;
  onFileChange: (e: React.ChangeEvent<HTMLInputElement>) => Promise<void>;
  onUploaded: (voice: VoiceProfile) => void;
  onNotify: (msg: string, isError?: boolean) => void;
  onClose: () => void;
}

export function SingleFileUploadTab({
  voice,
  tenantId,
  recording,
  submitting,
  telemetry,
  audioBlob,
  audioLabel,
  previewUrl,
  errorMsg,
  onSetSubmitting,
  onSetError,
  onStartRecord,
  onStopRecord,
  onFileChange,
  onUploaded,
  onNotify,
  onClose,
}: SingleFileUploadTabProps) {
  const [singleMode, setSingleMode] = useState<"record" | "upload">("record");
  const [recordStyle, setRecordStyle] = useState<"free" | "script">("free");
  const [singleTranscript, setSingleTranscript] = useState(
    voice.ref_transcript?.trim() || "",
  );

  async function handleSingleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!audioBlob || audioBlob.size < 44) {
      onSetError("請先錄音或選擇一個有效的 .wav 音檔。");
      return;
    }

    onSetSubmitting(true);
    onSetError(null);
    try {
      const submittedTranscript = singleTranscript.trim();
      const res = await uploadVoiceSample(
        voice.voice_id,
        {
          referenceAudio: audioBlob,
          refTranscript: submittedTranscript,
        },
        tenantId,
      );
      const autoText = res.voice.ref_transcript?.trim();
      if ((res.transcript_auto_generated || !submittedTranscript) && autoText) {
        onNotify(
          `已完成音質檢核（${res.metrics.duration_sec.toFixed(1)}s, SNR ${res.metrics.snr_db.toFixed(1)} dB），系統已自動轉寫逐字稿：「${autoText}」`,
        );
      } else {
        onNotify(
          `已完成音質檢核（${res.metrics.duration_sec.toFixed(1)}s, SNR ${res.metrics.snr_db.toFixed(1)} dB, ${res.metrics.lufs.toFixed(1)} LUFS）`,
        );
      }
      onUploaded(res.voice);
      onClose();
    } catch (err) {
      const msg = formatAudioApiError(err, "音檔上傳失敗");
      onSetError(msg);
      onNotify(msg, true);
    } finally {
      onSetSubmitting(false);
    }
  }

  return (
    <form
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
      onSubmit={(e) => void handleSingleSubmit(e)}
    >
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button
          type="button"
          className={`action-btn ${singleMode === "record" ? "action-btn-primary" : ""}`}
          disabled={recording}
          onClick={() => setSingleMode("record")}
        >
          麥克風直接錄音
        </button>
        <button
          type="button"
          className={`action-btn ${singleMode === "upload" ? "action-btn-primary" : ""}`}
          disabled={recording}
          onClick={() => setSingleMode("upload")}
        >
          上傳現有 .wav 音檔
        </button>
      </div>

      {singleMode === "record" && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <div className="corpus-filter-tabs" role="tablist" aria-label="錄音方式">
            <button
              type="button"
              role="tab"
              aria-selected={recordStyle === "free"}
              className={`corpus-filter-tab ${recordStyle === "free" ? "is-active" : ""}`}
              disabled={recording}
              onClick={() => setRecordStyle("free")}
            >
              無稿直錄
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={recordStyle === "script"}
              className={`corpus-filter-tab ${recordStyle === "script" ? "is-active" : ""}`}
              disabled={recording}
              onClick={() => setRecordStyle("script")}
            >
              照稿朗讀
            </button>
          </div>
          <span className="cell-subline">
            {recordStyle === "free"
              ? "自由說話 10–30 秒即可，不需照稿；送出後系統會自動轉寫逐字稿，也可選擇手動補填。"
              : "可依範本朗讀並微調逐字稿，留空送出亦可自動轉寫。"}
          </span>
        </div>
      )}

      <div className="field">
        {singleMode === "record" && recordStyle === "script" && (
          <>
            <span className="field-label">
              參考音建議 10–15 秒乾淨人聲，且逐字稿須與實際說話內容一致。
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
          </>
        )}
        <div className="field">
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              flexWrap: "wrap",
            }}
          >
            <span className="field-label">
              {singleMode === "record" && recordStyle === "free"
                ? "逐字稿（選填：留空送出將自動轉寫）"
                : "實際唸出的逐字稿（選填：留空送出將自動轉寫）"}
            </span>
            {(singleMode === "upload" || recordStyle === "script") && (
              <button
                type="button"
                className="action-btn"
                style={{ height: 28, fontSize: 12, padding: "0 8px" }}
                onClick={() => setSingleTranscript(DEFAULT_TRAINING_SCRIPT_TEXT)}
              >
                帶入範本朗讀稿
              </button>
            )}
          </div>
          <textarea
            className="textarea-ctrl textarea-script"
            rows={singleMode === "record" && recordStyle === "free" ? 3 : 6}
            placeholder="選填：留空送出將自動轉寫（若手動填寫請與實際說話內容一致）"
            value={singleTranscript}
            onChange={(e) => setSingleTranscript(e.target.value)}
          />
        </div>
      </div>

      {singleMode === "record" ? (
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
                onClick={() => void onStartRecord()}
              >
                開始錄音
              </button>
            ) : (
              <button
                type="button"
                className="action-btn action-btn-danger"
                onClick={() => void onStopRecord()}
              >
                停止錄音 ({telemetry.durationSec.toFixed(1)}s)
              </button>
            )}

            <span className="cell-subline">
              {recording
                ? `錄音中 ${telemetry.durationSec.toFixed(1)}s · 峰值 ${telemetry.peakDbfs.toFixed(1)} dBFS${telemetry.clipping ? " (過大爆音!)" : ""}`
                : "建議前後保留約 1 秒安靜停頓、距離麥克風 15–20 cm"}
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
              選擇 WAV 音檔（16/24-bit PCM WAV、取樣率 ≥ 16kHz）
            </span>
            <input
              type="file"
              accept=".wav,audio/wav"
              onChange={(e) => void onFileChange(e)}
            />
          </label>
        </div>
      )}

      {previewUrl && (
        <div className="field" style={{ gap: 6 }}>
          <span className="field-label">已就緒音訊：{audioLabel}</span>
          <audio controls src={previewUrl} style={{ width: "100%" }} />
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
  );
}

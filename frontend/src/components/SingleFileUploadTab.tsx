"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  formatAudioApiError,
  transcribeVoicePreview,
  uploadVoiceSample,
} from "@/lib/api";
import {
  BrowserSpeechRecognizer,
  isSpeechRecognitionSupported,
} from "@/lib/speech-recognition";
import type { VoiceProfile } from "@/lib/types";
import type { LiveAudioTelemetry } from "@/lib/wav-recorder";
import { LiveRecordControl } from "./LiveRecordControl";

export const DEFAULT_TRAINING_SCRIPT_LINES: string[] = [
  "大家好，今天是星期三，氣溫大約二十四度，非常適合在安靜的室內測試麥克風與語音品質。",
  "我們正在測試 RawTTS 的 Voice Cloning 系統，支援 API 串接、即時 SSE 串流，以及簡報批次輸出。",
  "請保持自然、穩定的說話速度，不要太快也不要太慢；如果有需要，可以在句尾稍微停頓半秒鐘。",
];

export const DEFAULT_TRAINING_SCRIPT_TEXT =
  DEFAULT_TRAINING_SCRIPT_LINES.join(" ");

export type SingleFileMode = "free_record" | "script_record" | "upload";

interface SingleFileUploadTabProps {
  mode: SingleFileMode;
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
  mode,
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
  const [singleTranscript, setSingleTranscript] = useState(
    voice.ref_transcript?.trim() || "",
  );
  const [speechSupported] = useState(() => isSpeechRecognitionSupported());
  const [speechInterim, setSpeechInterim] = useState("");
  const [transcribingPreview, setTranscribingPreview] = useState(false);
  const [previewStatus, setPreviewStatus] = useState<string | null>(null);

  const recognizerRef = useRef<BrowserSpeechRecognizer | null>(null);
  const userEditedAfterStopRef = useRef(false);
  const pendingPreviewRef = useRef(false);
  const prevBlobRef = useRef<Blob | null>(null);
  const activeBlobRef = useRef<Blob | null>(null);
  const mountedRef = useRef(true);

  const isRecordMode = mode === "free_record" || mode === "script_record";
  activeBlobRef.current = audioBlob;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      recognizerRef.current?.stop();
      recognizerRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (mode !== "free_record" || !recording) {
      return;
    }
    setPreviewStatus(null);
    setSingleTranscript("");
    userEditedAfterStopRef.current = false;

    if (!speechSupported) {
      return;
    }
    const rec = new BrowserSpeechRecognizer();
    recognizerRef.current = rec;
    rec.start({
      onUpdate: (finalText, interimText) => {
        setSingleTranscript(finalText);
        setSpeechInterim(interimText);
      },
      onError: () => {
        setSpeechInterim("");
      },
      onEnd: () => {
        setSpeechInterim("");
      },
    });

    return () => {
      rec.stop();
      if (recognizerRef.current === rec) {
        recognizerRef.current = null;
      }
      setSpeechInterim("");
    };
  }, [mode, recording, speechSupported]);

  async function runPreviewTranscribe(
    blob: Blob,
    options: { respectManualEdit: boolean },
  ) {
    setTranscribingPreview(true);
    setPreviewStatus("Whisper 精準轉寫校準中...");
    try {
      const res = await transcribeVoicePreview(tenantId, blob);
      if (!mountedRef.current || activeBlobRef.current !== blob) return;
      if (res.outcome === "ok" && res.transcript.trim()) {
        if (!options.respectManualEdit || !userEditedAfterStopRef.current) {
          setSingleTranscript(res.transcript.trim());
          setPreviewStatus("已自動轉寫，可直接編輯校準後送出");
        } else {
          setPreviewStatus("已保留您的手動編輯內容");
        }
      } else {
        setPreviewStatus(null);
      }
    } catch {
      if (mountedRef.current && activeBlobRef.current === blob) {
        setPreviewStatus(null);
      }
    } finally {
      if (mountedRef.current && activeBlobRef.current === blob) {
        setTranscribingPreview(false);
      }
    }
  }

  useEffect(() => {
    if (mode !== "free_record") {
      pendingPreviewRef.current = false;
      prevBlobRef.current = audioBlob;
      return;
    }

    if (recording) {
      pendingPreviewRef.current = true;
      prevBlobRef.current = audioBlob;
      return;
    }

    const blobChanged = audioBlob !== null && audioBlob !== prevBlobRef.current;
    if (pendingPreviewRef.current && blobChanged && audioBlob) {
      pendingPreviewRef.current = false;
      prevBlobRef.current = audioBlob;
      userEditedAfterStopRef.current = false;
      void runPreviewTranscribe(audioBlob, { respectManualEdit: true });
      return;
    }

    if (!audioBlob) {
      pendingPreviewRef.current = false;
      prevBlobRef.current = null;
      setTranscribingPreview(false);
      setPreviewStatus(null);
    } else {
      prevBlobRef.current = audioBlob;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recording, audioBlob, mode]);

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
      {mode === "free_record" && (
        <div className="cell-subline">
          自由說話 10–30 秒即可，不需照稿；送出後系統自動轉寫逐字稿
        </div>
      )}

      <div className="field">
        {mode === "script_record" && (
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
              {mode === "free_record"
                ? "逐字稿（選填：留空送出將自動轉寫）"
                : "實際唸出的逐字稿（選填：留空送出將自動轉寫）"}
            </span>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              {mode === "free_record" && audioBlob && !recording && !submitting && (
                <button
                  type="button"
                  className="action-btn"
                  style={{ height: 28, fontSize: 12, padding: "0 8px" }}
                  disabled={transcribingPreview}
                  onClick={() =>
                    void runPreviewTranscribe(audioBlob, {
                      respectManualEdit: false,
                    })
                  }
                >
                  {transcribingPreview ? "辨識中..." : "重新辨識"}
                </button>
              )}
              {(mode === "upload" || mode === "script_record") && (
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
          </div>
          <textarea
            className="textarea-ctrl textarea-script"
            rows={mode === "free_record" ? 3 : 6}
            placeholder="選填：留空送出將自動轉寫（若手動填寫請與實際說話內容一致）"
            value={singleTranscript}
            onChange={(e) => {
              if (!recording) {
                userEditedAfterStopRef.current = true;
              }
              setSingleTranscript(e.target.value);
            }}
          />
          {mode === "free_record" && (
            <div className="cell-subline">
              {recording
                ? speechSupported
                  ? speechInterim
                    ? `即時語音辨識中：${speechInterim}`
                    : "即時語音辨識中..."
                  : "瀏覽器不支援即時辨識，停止錄音後將自動以 Whisper 轉寫"
                : previewStatus}
            </div>
          )}
        </div>
      </div>

      {isRecordMode ? (
        <LiveRecordControl
          recording={recording}
          disabled={submitting}
          telemetry={telemetry}
          idleLabel="開始錄音"
          idleHint="建議前後保留約 1 秒安靜停頓、距離麥克風 15–20 cm"
          onStart={() => void onStartRecord()}
          onStop={() => void onStopRecord()}
        />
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

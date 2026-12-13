"use client";

import { useParams } from "next/navigation";
import React, { useEffect, useRef, useState } from "react";
import { IconMic } from "@/components/Icons";
import {
  ApiError,
  formatAudioApiError,
  getInvitePublic,
  resolveBlobUrl,
  uploadInviteAudio,
} from "@/lib/api";
import type { InvitePublicInfo, InviteUploadResponse } from "@/lib/types";
import {
  inspectWavFile,
  type LiveAudioTelemetry,
  type RecordedWav,
  WebAudioWavRecorder,
} from "@/lib/wav-recorder";

type RecordingSlot = "consent" | "reference";

function MeterPanel({
  label,
  telemetry,
}: {
  label: string;
  telemetry: LiveAudioTelemetry | null;
}) {
  if (!telemetry) return null;
  const snrOk = telemetry.snrDb >= 18;
  const barColor = telemetry.clipping
    ? "var(--err)"
    : snrOk
      ? "var(--ok)"
      : "var(--warn)";
  const levelPct = Math.max(
    0,
    Math.min(100, Math.round(((telemetry.rmsDbfs + 60) / 60) * 100)),
  );

  return (
    <div
      style={{
        border: "1px solid var(--border)",
        background: "var(--bg)",
        padding: 10,
        display: "flex",
        flexDirection: "column",
        gap: 6,
        fontSize: 12,
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 8,
        }}
      >
        <span>{label}</span>
        <span
          style={{
            fontFamily: "var(--font-mono)",
            color: barColor,
            fontWeight: 600,
          }}
        >
          {telemetry.clipping
            ? "CLIPPING 過載!"
            : snrOk
              ? `SNR ${telemetry.snrDb.toFixed(1)} dB (良好)`
              : `SNR ${telemetry.snrDb.toFixed(1)} dB (< 18 dB 偏低)`}
        </span>
      </div>
      <div className="meter-bar-track">
        <div
          className="meter-bar-fill"
          style={{ width: `${levelPct}%`, background: barColor }}
        />
      </div>
      <div
        className="cell-subline"
        style={{ display: "flex", justifyContent: "space-between" }}
      >
        <span>時長 {telemetry.durationSec.toFixed(1)}s</span>
        <span>
          Peak {telemetry.peakDbfs.toFixed(1)} dBFS · Floor{" "}
          {telemetry.noiseFloorDbfs.toFixed(1)} dBFS
        </span>
      </div>
    </div>
  );
}

export default function InviteRecorderPage() {
  const params = useParams<{ token: string }>();
  const token = typeof params?.token === "string" ? params.token : "";

  const [invite, setInvite] = useState<InvitePublicInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const [recording, setRecording] = useState(false);
  const [liveTelemetry, setLiveTelemetry] =
    useState<LiveAudioTelemetry | null>(null);
  const recorderRef = useRef<WebAudioWavRecorder | null>(null);

  const [recordStyle, setRecordStyle] = useState<"free" | "script">("free");
  const [referenceRec, setReferenceRec] = useState<RecordedWav | null>(null);
  const [refTranscript, setRefTranscript] = useState("");

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [uploadResult, setUploadResult] = useState<InviteUploadResponse | null>(
    null,
  );

  useEffect(() => {
    if (!token) return;
    setLoading(true);
    getInvitePublic(token)
      .then((info) => {
        setInvite(info);
        setLoadError(null);
      })
      .catch((err) => {
        setLoadError(
          err instanceof ApiError
            ? `[${err.errorCode}] ${err.message}`
            : "無法讀取錄音邀請資訊",
        );
      })
      .finally(() => setLoading(false));
  }, [token]);

  const handleStartRecording = async () => {
    if (recording) return;
    setSubmitError(null);
    const recorder = new WebAudioWavRecorder();
    recorderRef.current = recorder;
    try {
      await recorder.start((t) => setLiveTelemetry(t));
      setRecording(true);
    } catch (err) {
      recorderRef.current = null;
      setSubmitError(
        err instanceof Error ? err.message : "無法啟動麥克風錄音",
      );
    }
  };

  const handleStopRecording = async () => {
    const recorder = recorderRef.current;
    if (!recorder || !recording) return;
    try {
      const recorded = await recorder.stop();
      setReferenceRec(recorded);
    } finally {
      recorderRef.current = null;
      setRecording(false);
      setLiveTelemetry(null);
    }
  };

  const handleFileFallback = async (file: File | undefined) => {
    if (!file) return;
    setSubmitError(null);
    try {
      const parsed = await inspectWavFile(file);
      setReferenceRec(parsed);
    } catch (err) {
      setSubmitError(
        err instanceof Error ? err.message : "WAV 檔案讀取失敗",
      );
    }
  };

  const handleSubmit = async () => {
    if (!referenceRec) {
      setSubmitError("請先錄製或上傳語音樣本。");
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await uploadInviteAudio(token, {
        referenceAudio: referenceRec.blob,
        refTranscript: refTranscript.trim(),
      });
      setUploadResult(res);
    } catch (err) {
      setSubmitError(formatAudioApiError(err, "上傳音檔失敗，請重試。"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="invite-shell">
      <header className="studio-header">
        <div className="header-left">
          <span className="brand-title">RawTTS 線上提詞錄音室</span>
        </div>
        <div className="header-right">
          <span className="status-pill">免登入邀請通道</span>
        </div>
      </header>

      <main className="invite-body">
        {loading && (
          <div className="panel-box">載入邀請資訊與提詞腳本中...</div>
        )}

        {loadError && (
          <div className="panel-box" style={{ borderColor: "var(--err)" }}>
            <strong>邀請連結無效或已過期</strong>
            <span>{loadError}</span>
          </div>
        )}

        {invite && (
          <>
            <section className="panel-box">
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: 8,
                }}
              >
                <div>
                  <div style={{ fontSize: 16, fontWeight: 700 }}>
                    目標聲線：{invite.display_name}
                  </div>
                  <div className="cell-subline">
                    狀態 {invite.status} · 到期{" "}
                    {new Date(invite.expires_at).toLocaleString()}
                  </div>
                </div>
                <span className="badge">{invite.voice_id}</span>
              </div>
            </section>

            <section className="panel-box">
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: 8,
                }}
              >
                <span style={{ fontWeight: 600 }}>
                  語音樣本錄製 (保持安靜環境 SNR &ge; 18 dB)
                </span>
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
                    onClick={() => {
                      setRecordStyle("script");
                      if (!refTranscript.trim() && invite.prompt_script.length > 0) {
                        setRefTranscript(invite.prompt_script.join(" "));
                      }
                    }}
                  >
                    照稿朗讀
                  </button>
                </div>
              </div>

              {recordStyle === "free" ? (
                <div className="cell-subline">
                  自由說話 10–30 秒即可，不需照稿；送出後系統會自動轉寫逐字稿，也可選擇手動補填。
                </div>
              ) : (
                <div
                  style={{
                    border: "1px solid var(--border)",
                    background: "var(--bg)",
                    padding: 14,
                    fontSize: 16,
                    lineHeight: 1.75,
                  }}
                >
                  {invite.prompt_script.map((line, i) => (
                    <p key={i} style={{ margin: i === 0 ? 0 : "8px 0 0" }}>
                      {line}
                    </p>
                  ))}
                </div>
              )}

              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {recording ? (
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    style={{ background: "var(--err)", borderColor: "var(--err)" }}
                    onClick={() => void handleStopRecording()}
                  >
                    停止樣本錄音
                  </button>
                ) : (
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    disabled={submitting}
                    onClick={() => void handleStartRecording()}
                  >
                    <IconMic size={14} />
                    <span>{referenceRec ? "重錄語音樣本" : "開始錄製語音樣本"}</span>
                  </button>
                )}

                <label className="action-btn" style={{ cursor: "pointer" }}>
                  <span>上傳 .wav 檔案</span>
                  <input
                    type="file"
                    accept=".wav,audio/wav"
                    hidden
                    onChange={(e) =>
                      void handleFileFallback(e.target.files?.[0])
                    }
                  />
                </label>
              </div>

              {recording && (
                <MeterPanel label="即時收音監測" telemetry={liveTelemetry} />
              )}
              {referenceRec && !recording && (
                <>
                  <MeterPanel
                    label="已錄製樣本音檔"
                    telemetry={referenceRec.metrics}
                  />
                  <audio
                    controls
                    src={referenceRec.url}
                    style={{ width: "100%" }}
                  />
                </>
              )}

              <label className="field">
                <span className="field-label">
                  參考音檔逐字稿（選填：留空送出將自動轉寫）
                </span>
                <textarea
                  rows={recordStyle === "free" ? 3 : 6}
                  className="textarea-ctrl textarea-script"
                  placeholder="選填：留空送出將自動轉寫（若手動填寫請與實際說話內容一致）"
                  value={refTranscript}
                  onChange={(e) => setRefTranscript(e.target.value)}
                />
              </label>

              {submitError && (
                <div style={{ color: "var(--err)", fontSize: 13 }}>
                  {submitError}
                </div>
              )}

              <button
                type="button"
                className="action-btn action-btn-primary"
                style={{ minHeight: 46 }}
                disabled={submitting || recording || !referenceRec}
                onClick={() => void handleSubmit()}
              >
                {submitting ? "上傳與音質檢核中..." : "送出錄音並完成聲線建置"}
              </button>
            </section>

            {uploadResult && (
              <section
                className="panel-box"
                style={{ borderColor: "var(--ok)" }}
              >
                <div style={{ fontWeight: 700, color: "var(--ok)" }}>
                  上傳與伺服器音質檢核通過 ({uploadResult.voice.status})
                </div>
                {uploadResult.voice.ref_transcript && (
                  <div style={{ fontSize: 13 }}>
                    {uploadResult.transcript_auto_generated
                      ? "系統自動轉寫逐字稿："
                      : "逐字稿："}
                    「{uploadResult.voice.ref_transcript}」
                  </div>
                )}
                <div className="cell-subline">
                  時長 {uploadResult.metrics.duration_sec.toFixed(2)}s · 採樣率{" "}
                  {uploadResult.metrics.sample_rate}Hz · SNR{" "}
                  {uploadResult.metrics.snr_db.toFixed(1)} dB · 響度{" "}
                  {uploadResult.metrics.lufs.toFixed(1)} LUFS · Peak{" "}
                  {uploadResult.metrics.peak_dbfs.toFixed(1)} dBFS
                </div>
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  -23 LUFS 正規化預覽音檔：
                </div>
                <audio
                  controls
                  src={resolveBlobUrl(uploadResult.preview_url)}
                  style={{ width: "100%" }}
                />
              </section>
            )}
          </>
        )}
      </main>
    </div>
  );
}

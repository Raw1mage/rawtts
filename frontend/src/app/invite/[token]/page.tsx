"use client";

import { useParams } from "next/navigation";
import React, { useEffect, useRef, useState } from "react";
import { IconMic } from "@/components/Icons";
import {
  ApiError,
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

  const [activeSlot, setActiveSlot] = useState<RecordingSlot | null>(null);
  const [liveTelemetry, setLiveTelemetry] =
    useState<LiveAudioTelemetry | null>(null);
  const recorderRef = useRef<WebAudioWavRecorder | null>(null);

  const [consentRec, setConsentRec] = useState<RecordedWav | null>(null);
  const [referenceRec, setReferenceRec] = useState<RecordedWav | null>(null);
  const [refTranscript, setRefTranscript] = useState("");
  const [consentCodeInput, setConsentCodeInput] = useState("");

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
        setRefTranscript(info.prompt_script.join(" "));
        setConsentCodeInput(info.consent_code);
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

  const handleStartRecording = async (slot: RecordingSlot) => {
    if (activeSlot) return;
    setSubmitError(null);
    const recorder = new WebAudioWavRecorder();
    recorderRef.current = recorder;
    try {
      await recorder.start((t) => setLiveTelemetry(t));
      setActiveSlot(slot);
    } catch (err) {
      recorderRef.current = null;
      setSubmitError(
        err instanceof Error ? err.message : "無法啟動麥克風錄音",
      );
    }
  };

  const handleStopRecording = async () => {
    const recorder = recorderRef.current;
    const slot = activeSlot;
    if (!recorder || !slot) return;
    try {
      const recorded = await recorder.stop();
      if (slot === "consent") {
        setConsentRec(recorded);
      } else {
        setReferenceRec(recorded);
      }
    } finally {
      recorderRef.current = null;
      setActiveSlot(null);
      setLiveTelemetry(null);
    }
  };

  const handleFileFallback = async (
    slot: RecordingSlot,
    file: File | undefined,
  ) => {
    if (!file) return;
    setSubmitError(null);
    try {
      const parsed = await inspectWavFile(file);
      if (slot === "consent") {
        setConsentRec(parsed);
      } else {
        setReferenceRec(parsed);
      }
    } catch (err) {
      setSubmitError(
        err instanceof Error ? err.message : "WAV 檔案讀取失敗",
      );
    }
  };

  const handleSubmit = async () => {
    if (!consentRec || !referenceRec) {
      setSubmitError("請先完成授權聲明錄音與語音樣本錄音。");
      return;
    }
    if (!refTranscript.trim()) {
      setSubmitError("請填寫參考語音對應逐字稿。");
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      const res = await uploadInviteAudio(token, {
        consentAudio: consentRec.blob,
        referenceAudio: referenceRec.blob,
        refTranscript: refTranscript.trim(),
        consentCode: consentCodeInput.trim() || undefined,
      });
      setUploadResult(res);
    } catch (err) {
      setSubmitError(
        err instanceof ApiError
          ? `[${err.errorCode}] ${err.message}`
          : "上傳音檔失敗，請重試。",
      );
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

            {/* Step 1: Consent Recording */}
            <section className="panel-box">
              <div style={{ fontWeight: 600 }}>
                步驟 1：唸出授權聲明與驗證碼 (約 3–10 秒)
              </div>
              <div
                style={{
                  border: "1px solid var(--border)",
                  background: "var(--bg)",
                  padding: 12,
                  fontSize: 15,
                  lineHeight: 1.6,
                }}
              >
                「{invite.consent_phrase}」
              </div>

              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {activeSlot === "consent" ? (
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    style={{ background: "var(--err)", borderColor: "var(--err)" }}
                    onClick={() => void handleStopRecording()}
                  >
                    停止授權錄音
                  </button>
                ) : (
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    disabled={activeSlot !== null || submitting}
                    onClick={() => void handleStartRecording("consent")}
                  >
                    <IconMic size={14} />
                    <span>{consentRec ? "重錄授權聲明" : "開始錄製授權聲明"}</span>
                  </button>
                )}

                <label className="action-btn" style={{ cursor: "pointer" }}>
                  <span>上傳 .wav 檔案</span>
                  <input
                    type="file"
                    accept=".wav,audio/wav"
                    hidden
                    onChange={(e) =>
                      void handleFileFallback("consent", e.target.files?.[0])
                    }
                  />
                </label>
              </div>

              {activeSlot === "consent" && (
                <MeterPanel label="即時收音監測" telemetry={liveTelemetry} />
              )}
              {consentRec && activeSlot !== "consent" && (
                <>
                  <MeterPanel
                    label="已錄製授權音檔"
                    telemetry={consentRec.metrics}
                  />
                  <audio
                    controls
                    src={consentRec.url}
                    style={{ width: "100%" }}
                  />
                </>
              )}
            </section>

            {/* Step 2: Teleprompter Reference Recording */}
            <section className="panel-box">
              <div style={{ fontWeight: 600 }}>
                步驟 2：朗讀提詞機腳本 (建議 5–30 秒，保持安靜環境 SNR &ge; 18 dB)
              </div>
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

              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {activeSlot === "reference" ? (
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
                    disabled={activeSlot !== null || submitting}
                    onClick={() => void handleStartRecording("reference")}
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
                      void handleFileFallback("reference", e.target.files?.[0])
                    }
                  />
                </label>
              </div>

              {activeSlot === "reference" && (
                <MeterPanel label="即時收音監測" telemetry={liveTelemetry} />
              )}
              {referenceRec && activeSlot !== "reference" && (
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

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  參考音檔逐字稿 (可微調以符合實際朗讀內容)
                </span>
                <textarea
                  rows={3}
                  className="textarea-ctrl"
                  value={refTranscript}
                  onChange={(e) => setRefTranscript(e.target.value)}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  授權驗證碼
                </span>
                <input
                  type="text"
                  className="input-ctrl"
                  style={{ width: 140, fontFamily: "var(--font-mono)" }}
                  value={consentCodeInput}
                  onChange={(e) => setConsentCodeInput(e.target.value)}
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
                disabled={
                  submitting || activeSlot !== null || !consentRec || !referenceRec
                }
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

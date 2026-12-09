"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  ApiError,
  deleteVoiceSample,
  fetchPromptSets,
  fetchVoiceSamples,
  formatAudioApiError,
  getCorpusManifestUrl,
  resolveBlobUrl,
  setPrimaryVoiceSample,
  uploadPromptSample,
} from "@/lib/api";
import type {
  PromptSetItem,
  VoiceProfile,
  VoiceSampleListResponse,
  VoiceSampleRecord,
} from "@/lib/types";
import type { LiveAudioTelemetry } from "@/lib/wav-recorder";

interface GuidedPromptBankTabProps {
  voice: VoiceProfile;
  tenantId: string;
  recording: boolean;
  submitting: boolean;
  sampleActionBusy: boolean;
  telemetry: LiveAudioTelemetry;
  audioBlob: Blob | null;
  audioLabel: string;
  previewUrl: string | null;
  errorMsg: string | null;
  onSetSubmitting: (busy: boolean) => void;
  onSetSampleActionBusy: (busy: boolean) => void;
  onSetError: (msg: string | null) => void;
  onClearLocalAudio: () => void;
  onStartRecord: () => Promise<void>;
  onStopRecord: () => Promise<void>;
  onFileChange: (e: React.ChangeEvent<HTMLInputElement>) => Promise<void>;
  onUploaded: (voice: VoiceProfile) => void;
  onNotify: (msg: string, isError?: boolean) => void;
  onClose: () => void;
}

export function GuidedPromptBankTab({
  voice,
  tenantId,
  recording,
  submitting,
  sampleActionBusy,
  telemetry,
  audioBlob,
  audioLabel,
  previewUrl,
  errorMsg,
  onSetSubmitting,
  onSetSampleActionBusy,
  onSetError,
  onClearLocalAudio,
  onStartRecord,
  onStopRecord,
  onFileChange,
  onUploaded,
  onNotify,
  onClose,
}: GuidedPromptBankTabProps) {
  const [bankLoading, setBankLoading] = useState(true);
  const [bankError, setBankError] = useState<string | null>(null);
  const [prompts, setPrompts] = useState<PromptSetItem[]>([]);
  const [sampleMeta, setSampleMeta] = useState<VoiceSampleListResponse | null>(
    null,
  );
  const [selectedPromptId, setSelectedPromptId] = useState<string>("");
  const [promptTranscript, setPromptTranscript] = useState<string>("");

  const samplesByPromptId = useMemo(() => {
    const map = new Map<string, VoiceSampleRecord>();
    for (const s of sampleMeta?.samples ?? []) {
      map.set(s.prompt_id, s);
    }
    return map;
  }, [sampleMeta]);

  const activePrompt = useMemo(
    () =>
      prompts.find((p) => p.prompt_id === selectedPromptId) ??
      prompts[0] ??
      null,
    [prompts, selectedPromptId],
  );

  const activeSavedSample = activePrompt
    ? samplesByPromptId.get(activePrompt.prompt_id) ?? null
    : null;

  useEffect(() => {
    let cancelled = false;
    setBankLoading(true);
    setBankError(null);
    Promise.all([fetchPromptSets(), fetchVoiceSamples(tenantId, voice.voice_id)])
      .then(([setRes, listRes]) => {
        if (cancelled) return;
        setPrompts(setRes.prompts);
        setSampleMeta(listRes);
        const recordedIds = new Set(listRes.samples.map((s) => s.prompt_id));
        const firstUnrecorded =
          setRes.prompts.find((p) => !recordedIds.has(p.prompt_id)) ??
          setRes.prompts[0];
        if (firstUnrecorded) {
          setSelectedPromptId(firstUnrecorded.prompt_id);
          const existing = listRes.samples.find(
            (s) => s.prompt_id === firstUnrecorded.prompt_id,
          );
          setPromptTranscript(existing?.transcript || firstUnrecorded.script);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        const msg =
          err instanceof ApiError
            ? `[${err.errorCode}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "載入錄音題組失敗";
        setBankError(msg);
      })
      .finally(() => {
        if (!cancelled) setBankLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [tenantId, voice.voice_id]);

  const busy = recording || submitting || sampleActionBusy;

  function selectPrompt(prompt: PromptSetItem) {
    if (busy) return;
    onClearLocalAudio();
    setSelectedPromptId(prompt.prompt_id);
    const saved = samplesByPromptId.get(prompt.prompt_id);
    setPromptTranscript(saved?.transcript || prompt.script);
  }

  async function refreshSamples(): Promise<VoiceSampleListResponse | null> {
    const listRes = await fetchVoiceSamples(tenantId, voice.voice_id);
    setSampleMeta(listRes);
    return listRes;
  }

  async function handleSavePromptSample(advanceNext: boolean) {
    if (!activePrompt) return;
    if (!audioBlob || audioBlob.size < 44) {
      onSetError("請先錄製或選擇一個有效的 .wav 音檔。");
      return;
    }
    const cleanTranscript = promptTranscript.trim() || activePrompt.script;
    onSetSubmitting(true);
    onSetError(null);
    try {
      const res = await uploadPromptSample(tenantId, voice.voice_id, {
        referenceAudio: audioBlob,
        promptId: activePrompt.prompt_id,
        transcript: cleanTranscript,
        styleTag: activePrompt.style_tag,
        title: activePrompt.title,
      });
      onUploaded(res.voice);
      const listRes = await refreshSamples();
      onClearLocalAudio();
      onNotify(
        `已儲存第 ${activePrompt.order} 題「${activePrompt.title}」（${res.sample.duration_sec.toFixed(1)}s · SNR ${res.sample.snr_db.toFixed(1)} dB · ${res.completed_prompts}/${res.total_prompts} 題）`,
      );
      if (advanceNext && prompts.length > 0) {
        const recordedIds = new Set(
          (listRes?.samples ?? []).map((s) => s.prompt_id),
        );
        const curIdx = prompts.findIndex(
          (p) => p.prompt_id === activePrompt.prompt_id,
        );
        const orderedCandidates = [
          ...prompts.slice(curIdx + 1),
          ...prompts.slice(0, curIdx),
        ];
        const nextPrompt =
          orderedCandidates.find((p) => !recordedIds.has(p.prompt_id)) ??
          orderedCandidates[0];
        if (nextPrompt) {
          setSelectedPromptId(nextPrompt.prompt_id);
          const nextSaved = listRes?.samples.find(
            (s) => s.prompt_id === nextPrompt.prompt_id,
          );
          setPromptTranscript(nextSaved?.transcript || nextPrompt.script);
        }
      }
    } catch (err) {
      const msg = formatAudioApiError(err, "儲存本題錄音失敗");
      onSetError(msg);
      onNotify(msg, true);
    } finally {
      onSetSubmitting(false);
    }
  }

  async function handleSetPrimary(sample: VoiceSampleRecord) {
    onSetSampleActionBusy(true);
    onSetError(null);
    try {
      const res = await setPrimaryVoiceSample(
        tenantId,
        voice.voice_id,
        sample.sample_id,
      );
      onUploaded(res.voice);
      await refreshSamples();
      onNotify(`已將「${sample.title}」設為主基準音`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "設定主基準音失敗";
      onSetError(msg);
      onNotify(msg, true);
    } finally {
      onSetSampleActionBusy(false);
    }
  }

  async function handleDeleteSample(sample: VoiceSampleRecord) {
    onSetSampleActionBusy(true);
    onSetError(null);
    try {
      await deleteVoiceSample(tenantId, voice.voice_id, sample.sample_id);
      await refreshSamples();
      if (activePrompt) {
        setPromptTranscript(activePrompt.script);
      }
      onNotify(`已刪除「${sample.title}」錄音`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "刪除錄音失敗";
      onSetError(msg);
      onNotify(msg, true);
    } finally {
      onSetSampleActionBusy(false);
    }
  }

  const completedCount = sampleMeta?.completed_prompts ?? 0;
  const totalCount = sampleMeta?.total_prompts ?? (prompts.length || 8);
  const totalDurSec = sampleMeta?.total_duration_sec ?? 0;

  return (
    <>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
          padding: "8px 10px",
          border: "1px solid var(--border)",
          background: "var(--surface-2)",
        }}
      >
        <span style={{ fontSize: 13, fontWeight: 600 }}>
          已完成 {completedCount} / {totalCount} 題 · 累計{" "}
          {totalDurSec.toFixed(1)}s 語料
        </span>
        <span className="cell-subline">
          每題約 6–10 秒，錄完第 1 題即可試聽，唸錯隨時單題重錄
        </span>
      </div>

      {bankLoading ? (
        <div
          style={{
            padding: 16,
            border: "1px solid var(--border)",
            color: "var(--text-muted)",
            fontSize: 13,
          }}
        >
          正在載入 8 題引導錄音題組與既有語料...
        </div>
      ) : bankError ? (
        <div
          style={{
            padding: 12,
            border: "1px solid var(--err)",
            color: "var(--err)",
            fontSize: 13,
          }}
        >
          載入題組失敗：{bankError}
        </div>
      ) : activePrompt ? (
        <>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(132px, 1fr))",
              gap: 6,
            }}
          >
            {prompts.map((p) => {
              const saved = samplesByPromptId.get(p.prompt_id);
              const isActive = p.prompt_id === activePrompt.prompt_id;
              const prefix = saved?.is_primary ? "★ " : saved ? "✓ " : "";
              return (
                <button
                  key={p.prompt_id}
                  type="button"
                  disabled={busy}
                  onClick={() => selectPrompt(p)}
                  className={`action-btn ${isActive ? "action-btn-primary" : ""}`}
                  style={{
                    height: 34,
                    padding: "0 8px",
                    fontSize: 12,
                    justifyContent: "flex-start",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    borderColor: !isActive && saved ? "var(--ok)" : undefined,
                  }}
                  title={`${p.order}. ${p.title} (${p.style_label})`}
                >
                  <span
                    style={{
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {prefix}
                    {p.order} {p.title}
                  </span>
                </button>
              );
            })}
          </div>

          <div
            style={{
              border: "1px solid var(--border)",
              background: "var(--surface-2)",
              padding: 12,
              display: "flex",
              flexDirection: "column",
              gap: 10,
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                flexWrap: "wrap",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span style={{ fontSize: 14, fontWeight: 700 }}>
                  第 {activePrompt.order} 題 · {activePrompt.title}
                </span>
                <span
                  style={{
                    fontSize: 11,
                    padding: "2px 6px",
                    border: "1px solid var(--border)",
                    background: "var(--bg)",
                    color: "var(--text)",
                  }}
                >
                  {activePrompt.style_label}
                </span>
              </div>
              <span className="cell-subline">
                {activePrompt.phonetic_focus} · 建議{" "}
                {activePrompt.target_duration_sec[0]}–
                {activePrompt.target_duration_sec[1]} 秒
              </span>
            </div>

            <div
              style={{
                border: "1px solid var(--border)",
                background: "var(--bg)",
                padding: "14px 16px",
                fontSize: 17,
                lineHeight: 1.75,
                color: "var(--text)",
                letterSpacing: "0.01em",
              }}
            >
              {activePrompt.script}
            </div>

            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                flexWrap: "wrap",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                {!recording ? (
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    disabled={submitting || sampleActionBusy}
                    onClick={() => void onStartRecord()}
                  >
                    {audioBlob || activeSavedSample ? "重錄本題" : "開始錄音"}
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

                <label
                  className="action-btn"
                  style={{
                    cursor: busy ? "not-allowed" : "pointer",
                    opacity: busy ? 0.45 : 1,
                  }}
                >
                  改上傳本題音檔
                  <input
                    type="file"
                    accept=".wav,audio/wav"
                    disabled={busy}
                    style={{ display: "none" }}
                    onChange={(e) => void onFileChange(e)}
                  />
                </label>
              </div>

              <span
                className="cell-subline"
                style={{
                  color:
                    recording && telemetry.clipping
                      ? "var(--err)"
                      : recording && telemetry.durationSec > 15
                        ? "var(--warn)"
                        : undefined,
                }}
              >
                {recording
                  ? `錄音中 ${telemetry.durationSec.toFixed(1)}s · 峰值 ${telemetry.peakDbfs.toFixed(1)} dBFS${telemetry.clipping ? " (過大爆音!)" : telemetry.durationSec > 15 ? " (已超過 15s，建議簡短即可)" : ""}`
                  : "建議前後保留約 1 秒安靜停頓、一口氣自然唸完"}
              </span>
            </div>

            {previewUrl && audioBlob && (
              <div
                style={{
                  border: "1px solid var(--accent)",
                  background: "var(--bg)",
                  padding: 10,
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                }}
              >
                <div style={{ fontSize: 12, fontWeight: 600 }}>
                  新錄音待儲存：{audioLabel}
                </div>
                <audio controls src={previewUrl} style={{ width: "100%" }} />
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="action-btn"
                    disabled={submitting}
                    onClick={onClearLocalAudio}
                  >
                    捨棄重錄
                  </button>
                  <button
                    type="button"
                    className="action-btn"
                    disabled={submitting}
                    onClick={() => void handleSavePromptSample(false)}
                  >
                    {submitting ? "檢核儲存中..." : "儲存此題"}
                  </button>
                  <button
                    type="button"
                    className="action-btn action-btn-primary"
                    disabled={submitting}
                    onClick={() => void handleSavePromptSample(true)}
                  >
                    {submitting ? "檢核儲存中..." : "儲存並下一題"}
                  </button>
                </div>
              </div>
            )}

            {activeSavedSample && (
              <div
                style={{
                  border: "1px solid var(--border)",
                  background: "var(--bg)",
                  padding: 10,
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    flexWrap: "wrap",
                  }}
                >
                  <span style={{ fontSize: 12, fontWeight: 600 }}>
                    {activeSavedSample.is_primary ? "★ 主基準音 · " : "✓ 已儲存 · "}
                    時長 {activeSavedSample.duration_sec.toFixed(1)}s · SNR{" "}
                    {activeSavedSample.snr_db.toFixed(1)} dB
                  </span>
                  <div style={{ display: "flex", gap: 6 }}>
                    {!activeSavedSample.is_primary && (
                      <button
                        type="button"
                        className="action-btn"
                        style={{ height: 28, fontSize: 12, padding: "0 8px" }}
                        disabled={busy}
                        onClick={() => void handleSetPrimary(activeSavedSample)}
                      >
                        設為主基準音
                      </button>
                    )}
                    <button
                      type="button"
                      className="action-btn"
                      style={{
                        height: 28,
                        fontSize: 12,
                        padding: "0 8px",
                        color: "var(--err)",
                      }}
                      disabled={busy}
                      onClick={() => void handleDeleteSample(activeSavedSample)}
                    >
                      刪除此題錄音
                    </button>
                  </div>
                </div>
                <audio
                  key={activeSavedSample.sample_id}
                  controls
                  preload="none"
                  src={resolveBlobUrl(activeSavedSample.audio_url)}
                  style={{ width: "100%" }}
                />
              </div>
            )}

            <details>
              <summary
                style={{
                  cursor: "pointer",
                  fontSize: 12,
                  color: "var(--text-muted)",
                  userSelect: "none",
                }}
              >
                微調本題逐字稿（預設已帶入題目原文）
              </summary>
              <div style={{ marginTop: 8 }}>
                <textarea
                  className="textarea-ctrl"
                  rows={3}
                  value={promptTranscript}
                  onChange={(e) => setPromptTranscript(e.target.value)}
                  placeholder={activePrompt.script}
                />
              </div>
            </details>
          </div>
        </>
      ) : null}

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
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
          marginTop: 4,
        }}
      >
        <div>
          {completedCount > 0 && (
            <a
              href={getCorpusManifestUrl(voice.voice_id)}
              target="_blank"
              rel="noopener noreferrer"
              className="action-btn"
              style={{ textDecoration: "none", fontSize: 12, height: 32 }}
            >
              匯出 LoRA 語料清單 (JSON)
            </a>
          )}
        </div>
        <button
          type="button"
          className="action-btn action-btn-primary"
          disabled={busy}
          onClick={onClose}
        >
          完成並關閉
        </button>
      </div>
    </>
  );
}

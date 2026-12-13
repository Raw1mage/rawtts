"use client";

import React, { useRef, useState } from "react";
import { ApiError, createSingingCover } from "@/lib/api";
import type {
  SingingPitchMode,
  SingingProviderName,
  VoiceSampleRecord,
} from "@/lib/types";

interface SingingCoverFormProps {
  tenantId: string;
  voiceId: string;
  hasConsent: boolean;
  samples: VoiceSampleRecord[];
  onCreated: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

const MAX_SONG_BYTES = 100 * 1024 * 1024;

export function SingingCoverForm({
  tenantId,
  voiceId,
  hasConsent,
  samples,
  onCreated,
  onNotify,
}: SingingCoverFormProps) {
  const [songFile, setSongFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [selectedSampleId, setSelectedSampleId] = useState("");
  const [pitchMode, setPitchMode] = useState<SingingPitchMode>("auto");
  const [semiToneShift, setSemiToneShift] = useState(0);
  const [vocalGainDb, setVocalGainDb] = useState(0);
  const [instrumentalGainDb, setInstrumentalGainDb] = useState(0);
  const [provider, setProvider] = useState<SingingProviderName>("http-worker");
  const [submitting, setSubmitting] = useState(false);

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0] ?? null;
    if (!file) {
      setSongFile(null);
      setFileError(null);
      return;
    }
    if (file.size > MAX_SONG_BYTES) {
      setSongFile(null);
      setFileError(
        `檔案大小 ${(file.size / (1024 * 1024)).toFixed(1)} MiB 超過 100 MiB 上限，請壓縮後重試。`,
      );
      return;
    }
    setSongFile(file);
    setFileError(null);
  };

  const handleStartCover = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!voiceId || !songFile) return;
    setSubmitting(true);
    try {
      const form = new FormData();
      form.append("file", songFile, songFile.name);
      if (selectedSampleId) {
        form.append("sample_id", selectedSampleId);
      }
      form.append("pitch_shift_mode", pitchMode);
      form.append(
        "semi_tone_shift",
        String(pitchMode === "manual" ? semiToneShift : 0),
      );
      form.append("vocal_gain_db", String(vocalGainDb));
      form.append("instrumental_gain_db", String(instrumentalGainDb));
      form.append("provider", provider);

      const res = await createSingingCover(tenantId, voiceId, form);
      setSongFile(null);
      setFileError(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      onNotify(`已建立 AI 翻唱任務 (${res.singing_job_id})`);
      await onCreated();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "啟動 AI 翻唱失敗";
      onNotify(msg, true);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <>
      {!hasConsent && (
        <div style={{ fontSize: 12, color: "var(--err)" }}>
          此聲線尚未完成說話人授權錄音（consent_verified_at 為空），後端將拒絕翻唱合成。
        </div>
      )}

      <form
        onSubmit={(e) => void handleStartCover(e)}
        style={{ display: "flex", flexDirection: "column", gap: 10 }}
      >
        <div className="corpus-upload-row">
          <input
            ref={fileInputRef}
            type="file"
            accept=".wav,.mp3,.m4a,.flac,audio/*"
            aria-label="選擇原曲音檔"
            onChange={handleFileChange}
          />
          <span className="cell-subline">
            支援 WAV / MP3 / M4A / FLAC，上限 100 MiB
          </span>
        </div>
        {fileError && (
          <div style={{ fontSize: 12, color: "var(--err)" }}>{fileError}</div>
        )}

        <div className="training-grid-form">
          <label className="field">
            <span className="field-label">參考音片段 (sample_id)</span>
            <select
              className="select-ctrl"
              value={selectedSampleId}
              onChange={(e) => setSelectedSampleId(e.target.value)}
            >
              <option value="">自動挑選最佳 10–30 秒參考音</option>
              {samples.map((s) => (
                <option key={s.sample_id} value={s.sample_id}>
                  {s.title || s.sample_id} ({s.duration_sec.toFixed(1)}s)
                </option>
              ))}
            </select>
          </label>

          <label className="field">
            <span className="field-label">音高對齊模式</span>
            <select
              className="select-ctrl"
              value={pitchMode}
              onChange={(e) => setPitchMode(e.target.value as SingingPitchMode)}
            >
              <option value="auto">auto（自動對齊音域）</option>
              <option value="manual">manual（手動升降 Key）</option>
            </select>
          </label>

          <label className="field">
            <span className="field-label">
              升降 Key ({pitchMode === "manual" ? `${semiToneShift >= 0 ? "+" : ""}${semiToneShift} 半音` : "自動"})
            </span>
            <input
              type="range"
              min={-12}
              max={12}
              step={1}
              disabled={pitchMode !== "manual"}
              value={semiToneShift}
              onChange={(e) => setSemiToneShift(Number(e.target.value))}
            />
          </label>

          <label className="field">
            <span className="field-label">
              人聲增益 ({vocalGainDb >= 0 ? "+" : ""}{vocalGainDb} dB)
            </span>
            <input
              type="range"
              min={-6}
              max={6}
              step={0.5}
              value={vocalGainDb}
              onChange={(e) => setVocalGainDb(Number(e.target.value))}
            />
          </label>

          <label className="field">
            <span className="field-label">
              伴奏增益 ({instrumentalGainDb >= 0 ? "+" : ""}{instrumentalGainDb} dB)
            </span>
            <input
              type="range"
              min={-6}
              max={6}
              step={0.5}
              value={instrumentalGainDb}
              onChange={(e) => setInstrumentalGainDb(Number(e.target.value))}
            />
          </label>

          <label className="field">
            <span className="field-label">算力節點 (Provider)</span>
            <select
              className="select-ctrl"
              value={provider}
              onChange={(e) => setProvider(e.target.value as SingingProviderName)}
            >
              <option value="http-worker">
                http-worker（本機 RTX 3090 BS-RoFormer + SoulX-Singer-SVC）
              </option>
              <option value="mock">mock（離線測試）</option>
            </select>
          </label>
        </div>

        <div className="corpus-upload-row">
          <button
            type="submit"
            className="action-btn action-btn-primary"
            disabled={submitting || !songFile || !hasConsent || Boolean(fileError)}
          >
            {submitting ? "送出中..." : "開始 AI 翻唱"}
          </button>
        </div>
      </form>
    </>
  );
}

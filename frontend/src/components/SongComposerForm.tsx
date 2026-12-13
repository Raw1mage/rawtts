"use client";

import React, { useState } from "react";
import { ApiError, createSongGeneration } from "@/lib/api";
import type {
  SingingPitchMode,
  SongComposerProviderName,
  SongComposerTier,
  SongGenerationMode,
  SongLanguage,
  VoiceSampleRecord,
} from "@/lib/types";

interface SongComposerFormProps {
  tenantId: string;
  voiceId: string;
  hasConsent: boolean;
  samples: VoiceSampleRecord[];
  onCreated: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

export function SongComposerForm({
  tenantId,
  voiceId,
  hasConsent,
  samples,
  onCreated,
  onNotify,
}: SongComposerFormProps) {
  const [lyrics, setLyrics] = useState("");
  const [stylePrompt, setStylePrompt] = useState(
    "Taiwanese Mandarin pop ballad, warm piano, 88 BPM",
  );
  const [language, setLanguage] = useState<SongLanguage>("zh-TW");
  const [durationSec, setDurationSec] = useState(90);
  const [mode, setMode] = useState<SongGenerationMode>("voice_cloned");
  const [composerTier, setComposerTier] = useState<SongComposerTier>("2b-turbo");
  const [provider, setProvider] =
    useState<SongComposerProviderName>("http-worker");
  const [seedText, setSeedText] = useState("");
  const [selectedSampleId, setSelectedSampleId] = useState("");
  const [pitchMode, setPitchMode] = useState<SingingPitchMode>("auto");
  const [semiToneShift, setSemiToneShift] = useState(0);
  const [vocalGainDb, setVocalGainDb] = useState(0);
  const [instrumentalGainDb, setInstrumentalGainDb] = useState(0);
  const [submitting, setSubmitting] = useState(false);

  const trimmedLyrics = lyrics.trim();
  const trimmedStyle = stylePrompt.trim();
  const lyricsValid = trimmedLyrics.length >= 4 && trimmedLyrics.length <= 4000;
  const styleValid = trimmedStyle.length >= 3 && trimmedStyle.length <= 500;
  const consentBlocked = mode === "voice_cloned" && !hasConsent;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!voiceId || !lyricsValid || !styleValid || consentBlocked) return;
    setSubmitting(true);
    try {
      const parsedSeed = seedText.trim()
        ? Number.parseInt(seedText.trim(), 10)
        : null;
      const res = await createSongGeneration(tenantId, voiceId, {
        lyrics: trimmedLyrics,
        style_prompt: trimmedStyle,
        language,
        duration_sec: durationSec,
        mode,
        composer_tier: composerTier,
        provider,
        ...(parsedSeed !== null && Number.isFinite(parsedSeed)
          ? { seed: parsedSeed }
          : {}),
        ...(mode === "voice_cloned"
          ? {
              sample_id: selectedSampleId || null,
              pitch_shift_mode: pitchMode,
              semi_tone_shift: pitchMode === "manual" ? semiToneShift : 0,
              vocal_gain_db: vocalGainDb,
              instrumental_gain_db: instrumentalGainDb,
            }
          : {}),
      });
      onNotify(`已建立歌詞成曲任務 (${res.singing_job_id})`);
      await onCreated();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "啟動歌詞成曲失敗";
      onNotify(msg, true);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form
      onSubmit={(e) => void handleSubmit(e)}
      style={{ display: "flex", flexDirection: "column", gap: 10 }}
    >
      {consentBlocked && (
        <div style={{ fontSize: 12, color: "var(--err)" }}>
          專屬聲線換聲（voice_cloned）需先完成說話人授權錄音；或可先切換為「僅原曲快速試聽（base_only）」。
        </div>
      )}

      <label className="field">
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span className="field-label">歌詞內容 (4–4000 字)</span>
          <span className="cell-subline">{trimmedLyrics.length} / 4000</span>
        </div>
        <textarea
          className="textarea-ctrl"
          rows={5}
          maxLength={4000}
          placeholder={"[verse]\n夜風吹過台北的街\n[chorus]\n我們在星光下唱著這首歌"}
          value={lyrics}
          onChange={(e) => setLyrics(e.target.value)}
        />
      </label>

      <label className="field">
        <span className="field-label">曲風提示詞 (Style Prompt, 3–500 字)</span>
        <input
          type="text"
          className="input-ctrl"
          maxLength={500}
          placeholder="Taiwanese Mandarin pop ballad, warm piano, 88 BPM"
          value={stylePrompt}
          onChange={(e) => setStylePrompt(e.target.value)}
        />
      </label>

      <div className="training-grid-form">
        <label className="field">
          <span className="field-label">輸出模式</span>
          <select
            className="select-ctrl"
            value={mode}
            onChange={(e) => setMode(e.target.value as SongGenerationMode)}
          >
            <option value="voice_cloned">voice_cloned（專屬聲線換聲）</option>
            <option value="base_only">base_only（僅原曲快速試聽）</option>
          </select>
        </label>

        <label className="field">
          <span className="field-label">語言</span>
          <select
            className="select-ctrl"
            value={language}
            onChange={(e) => setLanguage(e.target.value as SongLanguage)}
          >
            <option value="zh-TW">zh-TW（台灣繁中）</option>
            <option value="zh">zh（華語）</option>
            <option value="en">en（英語）</option>
            <option value="zh-en">zh-en（中英混唱）</option>
          </select>
        </label>

        <label className="field">
          <span className="field-label">作曲模型階級</span>
          <select
            className="select-ctrl"
            value={composerTier}
            onChange={(e) => setComposerTier(e.target.value as SongComposerTier)}
          >
            <option value="2b-turbo">2b-turbo（本機 RTX 3090）</option>
            <option value="xl-4b">xl-4b（雲端 / 排程）</option>
          </select>
        </label>

        <label className="field">
          <span className="field-label">算力節點 (Provider)</span>
          <select
            className="select-ctrl"
            value={provider}
            onChange={(e) =>
              setProvider(e.target.value as SongComposerProviderName)
            }
          >
            <option value="http-worker">http-worker（本機 GPU）</option>
            <option value="dginfra-batch">dginfra-batch（雲端批次 GPU）</option>
            <option value="mock">mock（離線測試）</option>
          </select>
        </label>

        <label className="field">
          <span className="field-label">歌曲長度 ({durationSec}s)</span>
          <input
            type="range"
            min={15}
            max={240}
            step={5}
            value={durationSec}
            onChange={(e) => setDurationSec(Number(e.target.value))}
          />
        </label>

        <label className="field">
          <span className="field-label">Seed（選填）</span>
          <input
            type="number"
            className="input-ctrl"
            placeholder="留空則隨機"
            value={seedText}
            onChange={(e) => setSeedText(e.target.value)}
          />
        </label>
      </div>

      {mode === "voice_cloned" && (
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
        </div>
      )}

      <div className="corpus-upload-row">
        <button
          type="submit"
          className="action-btn action-btn-primary"
          disabled={submitting || !lyricsValid || !styleValid || consentBlocked}
        >
          {submitting ? "送出中..." : "生成原創歌曲"}
        </button>
      </div>
    </form>
  );
}

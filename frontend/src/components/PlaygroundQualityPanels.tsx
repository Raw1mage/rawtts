"use client";

import React from "react";
import type { VoiceProfile } from "@/lib/types";
import { DEFAULT_TRAINING_SCRIPT_TEXT } from "./DirectSampleModal";

export interface QualityPreset {
  id: "accurate" | "balanced" | "lively";
  label: string;
  temperature: number;
  topP: number;
  repetitionPenalty: number;
  chunkLength: number;
}

export const QUALITY_PRESETS: QualityPreset[] = [
  {
    id: "accurate",
    label: "精準唸稿（推薦）",
    temperature: 0.3,
    topP: 0.6,
    repetitionPenalty: 1.15,
    chunkLength: 150,
  },
  {
    id: "balanced",
    label: "平衡自然",
    temperature: 0.5,
    topP: 0.7,
    repetitionPenalty: 1.15,
    chunkLength: 200,
  },
  {
    id: "lively",
    label: "活潑語氣",
    temperature: 0.7,
    topP: 0.8,
    repetitionPenalty: 1.1,
    chunkLength: 200,
  },
];

interface PlaygroundQualityPanelsProps {
  voice: VoiceProfile;
  sampleCount: number;
  totalPrompts: number;
  refTranscriptDraft: string;
  savingTranscript: boolean;
  temperature: number;
  topP: number;
  repetitionPenalty: number;
  chunkLength: number;
  seedText: string;
  onChangeRefTranscript: (value: string) => void;
  onSaveRefTranscript: (value: string) => Promise<void>;
  onApplyPreset: (preset: QualityPreset) => void;
  onChangeTemperature: (value: number) => void;
  onChangeTopP: (value: number) => void;
  onChangeRepetitionPenalty: (value: number) => void;
  onChangeChunkLength: (value: number) => void;
  onChangeSeedText: (value: string) => void;
}

export function PlaygroundQualityPanels({
  voice,
  sampleCount,
  totalPrompts,
  refTranscriptDraft,
  savingTranscript,
  temperature,
  topP,
  repetitionPenalty,
  chunkLength,
  seedText,
  onChangeRefTranscript,
  onSaveRefTranscript,
  onApplyPreset,
  onChangeTemperature,
  onChangeTopP,
  onChangeRepetitionPenalty,
  onChangeChunkLength,
  onChangeSeedText,
}: PlaygroundQualityPanelsProps) {
  const showTranscriptWarning =
    refTranscriptDraft.trim() === DEFAULT_TRAINING_SCRIPT_TEXT ||
    (voice.audio_metrics?.duration_sec ?? 0) > 20;

  return (
    <>
      <details
        style={{
          border: "1px solid var(--border)",
          background: "var(--surface-2)",
          padding: "8px 10px",
        }}
        open={showTranscriptWarning}
      >
        <summary
          style={{
            cursor: "pointer",
            fontSize: 12,
            fontWeight: 600,
            userSelect: "none",
          }}
        >
          參考音與逐字稿
          {voice.audio_metrics
            ? `（${voice.audio_metrics.duration_sec.toFixed(1)}s · SNR ${voice.audio_metrics.snr_db.toFixed(1)} dB）`
            : "（尚未錄音）"}
          {(sampleCount > 0 || totalPrompts > 0) && (
            <span
              style={{
                marginLeft: 6,
                padding: "1px 6px",
                border: "1px solid var(--border)",
                background: "var(--bg)",
                fontSize: 11,
                fontWeight: 500,
              }}
            >
              題組語料 {sampleCount}/{totalPrompts || 8} 題
            </span>
          )}
        </summary>
        <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
          {showTranscriptWarning && (
            <div style={{ fontSize: 12, color: "var(--warn)", lineHeight: 1.5 }}>
              若您的錄音內容並非這段範本文字，不吻合的逐字稿會導致模型嚴重漏字／唸錯，請改為實際逐字稿或清空。
            </div>
          )}
          <textarea
            rows={3}
            className="textarea-ctrl"
            placeholder="輸入與參考音完全一致的逐字稿（若不確定可留空）"
            value={refTranscriptDraft}
            onChange={(e) => onChangeRefTranscript(e.target.value)}
          />
          <div style={{ display: "flex", gap: 8 }}>
            <button
              type="button"
              className="action-btn action-btn-primary"
              style={{ flex: 1, height: 32, fontSize: 12 }}
              disabled={savingTranscript}
              onClick={() => void onSaveRefTranscript(refTranscriptDraft)}
            >
              {savingTranscript ? "儲存中..." : "儲存逐字稿"}
            </button>
            <button
              type="button"
              className="action-btn"
              style={{ height: 32, fontSize: 12 }}
              disabled={savingTranscript}
              onClick={() => void onSaveRefTranscript("")}
            >
              清空逐字稿
            </button>
          </div>
        </div>
      </details>

      <details
        style={{
          border: "1px solid var(--border)",
          background: "var(--surface-2)",
          padding: "8px 10px",
        }}
      >
        <summary
          style={{
            cursor: "pointer",
            fontSize: 12,
            fontWeight: 600,
            userSelect: "none",
          }}
        >
          品質與穩定度參數（T={temperature.toFixed(2)} · top_p={topP.toFixed(2)}）
        </summary>
        <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {QUALITY_PRESETS.map((preset) => {
              const active =
                Math.abs(temperature - preset.temperature) < 0.01 &&
                Math.abs(topP - preset.topP) < 0.01 &&
                Math.abs(repetitionPenalty - preset.repetitionPenalty) < 0.01 &&
                chunkLength === preset.chunkLength;
              return (
                <button
                  key={preset.id}
                  type="button"
                  className={`action-btn ${active ? "action-btn-primary" : ""}`}
                  style={{ height: 28, fontSize: 12, padding: "0 8px" }}
                  onClick={() => onApplyPreset(preset)}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
              gap: 8,
            }}
          >
            <label className="field">
              <span className="field-label">Temperature ({temperature.toFixed(2)})</span>
              <input
                type="range"
                min={0.05}
                max={1.5}
                step={0.05}
                value={temperature}
                onChange={(e) => onChangeTemperature(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">Top-P ({topP.toFixed(2)})</span>
              <input
                type="range"
                min={0.1}
                max={1.0}
                step={0.05}
                value={topP}
                onChange={(e) => onChangeTopP(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">
                Repetition Penalty ({repetitionPenalty.toFixed(2)})
              </span>
              <input
                type="range"
                min={1.0}
                max={2.0}
                step={0.05}
                value={repetitionPenalty}
                onChange={(e) => onChangeRepetitionPenalty(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">Chunk Length ({chunkLength})</span>
              <input
                type="range"
                min={50}
                max={500}
                step={10}
                value={chunkLength}
                onChange={(e) => onChangeChunkLength(Number(e.target.value))}
              />
            </label>
          </div>
          <label className="field">
            <span className="field-label">Seed（留空為隨機）</span>
            <input
              type="number"
              min={0}
              max={2147483647}
              className="input-ctrl"
              placeholder="隨機"
              value={seedText}
              onChange={(e) => onChangeSeedText(e.target.value)}
            />
          </label>
        </div>
      </details>
    </>
  );
}

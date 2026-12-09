"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  ApiError,
  resolveBlobUrl,
  synthesizeDeck,
  synthesizeSingle,
  updateVoiceDictionary,
  updateVoiceProfile,
} from "@/lib/api";
import type {
  JobProgressEvent,
  ProviderName,
  SynthesisDeckResponse,
  SynthesisSingleResponse,
  VoiceProfile,
} from "@/lib/types";
import { DEFAULT_TRAINING_SCRIPT_TEXT } from "./DirectSampleModal";
import { IconClose, IconPlus } from "./Icons";

interface PlaygroundDrawerProps {
  voice: VoiceProfile | null;
  tenantId: string;
  defaultProvider: ProviderName;
  healthLoaded: boolean;
  providerReady: boolean;
  providerDetail: string;
  availableEngines: string[];
  defaultEngine: string;
  latestProgress: JobProgressEvent | null;
  onClose: () => void;
  onVoiceUpdated: (voice: VoiceProfile) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

interface DictRow {
  term: string;
  reading: string;
}

interface SlideRow {
  slide_id: string;
  text: string;
}

const PROVIDERS: ProviderName[] = [
  "mock",
  "http-worker",
  "dginfra-batch",
  "vgpumcp-slot",
];

const PROVIDER_LABELS: Record<ProviderName, string> = {
  mock: "mock（測試波形 · 非真實人聲）",
  "http-worker": "http-worker（自架 GPU 推論節點）",
  "dginfra-batch": "dginfra-batch（ModaOne 批次 GPU）",
  "vgpumcp-slot": "vgpumcp-slot（Colab GPU 槽位）",
};

interface QualityPreset {
  id: "accurate" | "balanced" | "lively";
  label: string;
  temperature: number;
  topP: number;
  repetitionPenalty: number;
  chunkLength: number;
}

const QUALITY_PRESETS: QualityPreset[] = [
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

export function PlaygroundDrawer({
  voice,
  tenantId,
  defaultProvider,
  healthLoaded,
  providerReady,
  providerDetail,
  availableEngines,
  defaultEngine,
  latestProgress,
  onClose,
  onVoiceUpdated,
  onNotify,
}: PlaygroundDrawerProps) {
  const [tab, setTab] = useState<"single" | "deck">("single");
  const [provider, setProvider] = useState<ProviderName>(defaultProvider);
  const [providerOverridden, setProviderOverridden] = useState(false);
  const [engine, setEngine] = useState<string>("");
  const [speed, setSpeed] = useState(1.0);
  const [temperature, setTemperature] = useState(0.3);
  const [topP, setTopP] = useState(0.6);
  const [repetitionPenalty, setRepetitionPenalty] = useState(1.15);
  const [chunkLength, setChunkLength] = useState(150);
  const [seedText, setSeedText] = useState("");
  const [refTranscriptDraft, setRefTranscriptDraft] = useState("");
  const [savingTranscript, setSavingTranscript] = useState(false);
  const [text, setText] = useState(
    "歡迎使用 RawTTS 台灣語音工作站。[0.5s] 我們支援專案簡報與中英混讀合成。",
  );
  const [dictRows, setDictRows] = useState<DictRow[]>([]);
  const [savingDict, setSavingDict] = useState(false);

  const [synthBusy, setSynthBusy] = useState(false);
  const [singleResult, setSingleResult] =
    useState<SynthesisSingleResponse | null>(null);
  const [audioError, setAudioError] = useState<string | null>(null);

  const [slides, setSlides] = useState<SlideRow[]>([
    { slide_id: "P01", text: "大家好，這是第一頁簡報的旁白測試。" },
    { slide_id: "P02", text: "第二頁介紹 API 與 MCP 自動化串接流程。" },
  ]);
  const [deckBusy, setDeckBusy] = useState(false);
  const [deckResult, setDeckResult] = useState<SynthesisDeckResponse | null>(
    null,
  );

  const prevVoiceIdRef = useRef<string | null>(null);
  const defaultProviderRef = useRef<ProviderName>(defaultProvider);
  defaultProviderRef.current = defaultProvider;

  useEffect(() => {
    if (!voice) {
      prevVoiceIdRef.current = null;
      return;
    }
    if (prevVoiceIdRef.current === voice.voice_id) {
      return;
    }
    prevVoiceIdRef.current = voice.voice_id;
    setSpeed(voice.default_speed || 1.0);
    setProviderOverridden(false);
    setProvider(defaultProviderRef.current);
    setEngine("");
    setRefTranscriptDraft(voice.ref_transcript ?? "");
    const entries = Object.entries(voice.pronunciation_dict || {}).map(
      ([term, reading]) => ({ term, reading }),
    );
    setDictRows(entries);
    setSingleResult(null);
    setDeckResult(null);
    setAudioError(null);
  }, [voice]);

  useEffect(() => {
    if (!providerOverridden) {
      setProvider(defaultProvider);
    }
  }, [defaultProvider, providerOverridden]);

  if (!voice) return null;

  const canPreview = voice.status === "PREVIEW_READY";
  const canSynth = voice.status === "PUBLISHED";

  const buildDictMap = (): Record<string, string> => {
    const out: Record<string, string> = {};
    for (const row of dictRows) {
      const k = row.term.trim();
      const v = row.reading.trim();
      if (k && v) out[k] = v;
    }
    return out;
  };

  const handleSaveDict = async () => {
    setSavingDict(true);
    try {
      const updated = await updateVoiceDictionary(
        tenantId,
        voice.voice_id,
        buildDictMap(),
        true,
      );
      onVoiceUpdated(updated);
      onNotify("發音字典已儲存");
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : "儲存字典失敗";
      onNotify(msg, true);
    } finally {
      setSavingDict(false);
    }
  };

  const buildQualityPayload = () => {
    const parsedSeed = seedText.trim() ? Number.parseInt(seedText.trim(), 10) : NaN;
    return {
      ...(provider === "http-worker" && engine ? { engine } : {}),
      temperature,
      top_p: topP,
      repetition_penalty: repetitionPenalty,
      chunk_length: chunkLength,
      ...(Number.isFinite(parsedSeed) && parsedSeed >= 0 ? { seed: parsedSeed } : {}),
    };
  };

  const applyPreset = (preset: QualityPreset) => {
    setTemperature(preset.temperature);
    setTopP(preset.topP);
    setRepetitionPenalty(preset.repetitionPenalty);
    setChunkLength(preset.chunkLength);
  };

  const handleSaveRefTranscript = async (nextValue: string) => {
    setSavingTranscript(true);
    try {
      const updated = await updateVoiceProfile(tenantId, voice.voice_id, {
        ref_transcript: nextValue.trim(),
      });
      setRefTranscriptDraft(updated.ref_transcript ?? "");
      onVoiceUpdated(updated);
      onNotify(nextValue.trim() ? "參考音逐字稿已更新" : "參考音逐字稿已清空");
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "更新逐字稿失敗";
      onNotify(msg, true);
    } finally {
      setSavingTranscript(false);
    }
  };

  const handleSynthesizeSingle = async (previewMode: boolean) => {
    if (!text.trim()) {
      onNotify("請輸入合成文字", true);
      return;
    }
    setSynthBusy(true);
    setAudioError(null);
    try {
      const res = await synthesizeSingle(tenantId, {
        voice_id: voice.voice_id,
        text: text.trim(),
        speed,
        provider,
        dict_overrides: buildDictMap(),
        preview: previewMode,
        ...buildQualityPayload(),
      });
      setSingleResult(res);
      onNotify(`合成完成 (${res.duration_sec.toFixed(2)}s)`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "合成失敗";
      onNotify(msg, true);
    } finally {
      setSynthBusy(false);
    }
  };

  const handleSynthesizeDeck = async () => {
    const validSlides = slides
      .map((s) => ({ slide_id: s.slide_id.trim(), text: s.text.trim() }))
      .filter((s) => s.slide_id && s.text);
    if (validSlides.length === 0) {
      onNotify("請至少填寫一頁有效的投影片文字", true);
      return;
    }
    setDeckBusy(true);
    try {
      const res = await synthesizeDeck(tenantId, {
        voice_id: voice.voice_id,
        slides: validSlides,
        speed,
        provider,
        dict_overrides: buildDictMap(),
        ...buildQualityPayload(),
      });
      setDeckResult(res);
      onNotify(`簡報批次合成完成 (${res.slide_count} 頁)`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "批次合成失敗";
      onNotify(msg, true);
    } finally {
      setDeckBusy(false);
    }
  };

  const activeProgress =
    latestProgress && latestProgress.voice_id === voice.voice_id
      ? latestProgress
      : null;

  return (
    <aside className="playground-drawer" aria-label="語音測試與發音字典面板">
      <div className="drawer-header">
        <div style={{ minWidth: 0 }}>
          <div className="cell-title">{voice.display_name}</div>
          <div className="cell-subline">
            {voice.voice_id} · {voice.status}
          </div>
        </div>
        <button
          type="button"
          className="icon-btn"
          onClick={onClose}
          aria-label="關閉面板"
          title="關閉面板"
        >
          <IconClose />
        </button>
      </div>

      <div className="drawer-tabs">
        <button
          type="button"
          className={`drawer-tab ${tab === "single" ? "drawer-tab-active" : ""}`}
          onClick={() => setTab("single")}
        >
          單句測試與發音字典
        </button>
        <button
          type="button"
          className={`drawer-tab ${tab === "deck" ? "drawer-tab-active" : ""}`}
          onClick={() => setTab("deck")}
        >
          簡報批次合成
        </button>
      </div>

      <div className="drawer-body">
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
            gap: 8,
          }}
        >
          <label style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              GPU Satellite
            </span>
            <select
              className="select-ctrl"
              style={{ width: "100%", minWidth: 0 }}
              value={provider}
              onChange={(e) => {
                setProviderOverridden(true);
                setProvider(e.target.value as ProviderName);
              }}
            >
              {PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_LABELS[p]}
                  {p === defaultProvider ? " ★ 伺服器預設" : ""}
                </option>
              ))}
            </select>
          </label>
          <label style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              語速 ({speed.toFixed(2)}x)
            </span>
            <input
              type="range"
              min={0.5}
              max={2.0}
              step={0.05}
              value={speed}
              onChange={(e) => setSpeed(Number(e.target.value))}
              style={{ marginTop: 8 }}
            />
          </label>
        </div>

        {provider === "mock" && (healthLoaded || providerOverridden) ? (
          <div style={{ fontSize: 12, color: "var(--warn)" }}>
            目前使用 mock 測試波形（非克隆人聲）；真實 GPU 克隆請切換為 http-worker。
          </div>
        ) : providerOverridden && provider !== defaultProvider ? (
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            已覆寫伺服器預設（目前伺服器預設：{defaultProvider}）。
          </div>
        ) : healthLoaded && !providerReady && providerDetail ? (
          <div style={{ fontSize: 12, color: "var(--warn)" }}>
            伺服器預設 {defaultProvider} 尚未就緒：{providerDetail}
          </div>
        ) : null}

        {provider === "http-worker" && availableEngines.length > 0 && (
          <label className="field">
            <span className="field-label">底模引擎（Engine）</span>
            <select
              className="select-ctrl"
              style={{ width: "100%", minWidth: 0 }}
              value={engine}
              onChange={(e) => setEngine(e.target.value)}
            >
              <option value="">
                預設 ({defaultEngine || "伺服器設定"})
              </option>
              {availableEngines.map((eng) => (
                <option key={eng} value={eng}>
                  {eng}
                </option>
              ))}
            </select>
          </label>
        )}

        <details
          style={{
            border: "1px solid var(--border)",
            background: "var(--surface-2)",
            padding: "8px 10px",
          }}
          open={
            refTranscriptDraft.trim() === DEFAULT_TRAINING_SCRIPT_TEXT ||
            (voice.audio_metrics?.duration_sec ?? 0) > 20
          }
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
          </summary>
          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
            {(refTranscriptDraft.trim() === DEFAULT_TRAINING_SCRIPT_TEXT ||
              (voice.audio_metrics?.duration_sec ?? 0) > 20) && (
              <div style={{ fontSize: 12, color: "var(--warn)", lineHeight: 1.5 }}>
                若您的錄音內容並非這段範本文字，不吻合的逐字稿會導致模型嚴重漏字／唸錯，請改為實際逐字稿或清空。
              </div>
            )}
            <textarea
              rows={3}
              className="textarea-ctrl"
              placeholder="輸入與參考音完全一致的逐字稿（若不確定可留空）"
              value={refTranscriptDraft}
              onChange={(e) => setRefTranscriptDraft(e.target.value)}
            />
            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                className="action-btn action-btn-primary"
                style={{ flex: 1, height: 32, fontSize: 12 }}
                disabled={savingTranscript}
                onClick={() => void handleSaveRefTranscript(refTranscriptDraft)}
              >
                {savingTranscript ? "儲存中..." : "儲存逐字稿"}
              </button>
              <button
                type="button"
                className="action-btn"
                style={{ height: 32, fontSize: 12 }}
                disabled={savingTranscript}
                onClick={() => void handleSaveRefTranscript("")}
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
                    onClick={() => applyPreset(preset)}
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
                  onChange={(e) => setTemperature(Number(e.target.value))}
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
                  onChange={(e) => setTopP(Number(e.target.value))}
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
                  onChange={(e) => setRepetitionPenalty(Number(e.target.value))}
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
                  onChange={(e) => setChunkLength(Number(e.target.value))}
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
                onChange={(e) => setSeedText(e.target.value)}
              />
            </label>
          </div>
        </details>

        {tab === "single" ? (
          <>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                }}
              >
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  測試文本
                </span>
                <button
                  type="button"
                  className="action-btn"
                  style={{ height: 28, fontSize: 12, padding: "0 8px" }}
                  onClick={() => setText((prev) => `${prev}[0.5s]`)}
                >
                  插入 [0.5s] 停頓
                </button>
              </div>
              <textarea
                rows={4}
                className="textarea-ctrl"
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  type="button"
                  className="action-btn"
                  style={{ flex: 1 }}
                  disabled={synthBusy || (!canPreview && !canSynth)}
                  onClick={() => void handleSynthesizeSingle(true)}
                >
                  {synthBusy ? "處理中..." : "試聽合成 (Preview)"}
                </button>
                <button
                  type="button"
                  className="action-btn action-btn-primary"
                  style={{ flex: 1 }}
                  disabled={synthBusy || !canSynth}
                  onClick={() => void handleSynthesizeSingle(false)}
                >
                  {synthBusy ? "處理中..." : "正式合成"}
                </button>
              </div>
              {!canPreview && !canSynth && (
                <div style={{ fontSize: 12, color: "var(--warn)" }}>
                  聲線狀態為 {voice.status}，需先完成錄音邀請上傳才可合成。
                </div>
              )}
            </div>

            {singleResult && (
              <div className="panel-box">
                <div style={{ fontSize: 12, fontWeight: 600 }}>
                  合成結果 ({singleResult.provider})
                </div>
                <audio
                  key={`${singleResult.job_id}-${singleResult.audio_url}`}
                  controls
                  preload="auto"
                  src={resolveBlobUrl(singleResult.audio_url)}
                  style={{ width: "100%" }}
                  onError={(e) => {
                    const mediaErr = e.currentTarget.error;
                    const codeMap: Record<number, string> = {
                      1: "音訊載入已中止",
                      2: "網路錯誤導致音訊載入失敗",
                      3: "音訊解碼失敗（格式或內容損毀）",
                      4: "無法載入音訊來源（404 / 格式不支援）",
                    };
                    const detail = mediaErr
                      ? (codeMap[mediaErr.code] ?? `MediaError code=${mediaErr.code}`)
                      : "未知音訊載入錯誤";
                    setAudioError(
                      `${detail}（URL: ${resolveBlobUrl(singleResult.audio_url)}）`,
                    );
                  }}
                />
                {audioError && (
                  <div style={{ fontSize: 12, color: "var(--err)" }}>
                    {audioError}
                  </div>
                )}
                <div className="cell-subline">
                  時長 {singleResult.duration_sec.toFixed(2)}s ·{" "}
                  {singleResult.sample_rate}Hz
                </div>
                <div className="cell-subline">
                  SHA256: {singleResult.sha256.slice(0, 16)}…
                </div>
                <a
                  href={resolveBlobUrl(singleResult.audio_url)}
                  download={`${singleResult.job_id}.wav`}
                  className="action-btn"
                  style={{ textDecoration: "none", justifyContent: "center" }}
                >
                  下載 WAV
                </a>
              </div>
            )}

            <div
              style={{
                borderTop: "1px solid var(--border)",
                paddingTop: 10,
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
                }}
              >
                <span style={{ fontSize: 12, fontWeight: 600 }}>
                  台灣詞彙發音字典
                </span>
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    type="button"
                    className="icon-btn"
                    style={{ width: 30, height: 30 }}
                    aria-label="新增字典詞條"
                    title="新增字典詞條"
                    onClick={() =>
                      setDictRows((prev) => [...prev, { term: "", reading: "" }])
                    }
                  >
                    <IconPlus size={14} />
                  </button>
                  <button
                    type="button"
                    className="action-btn"
                    style={{ height: 30, fontSize: 12, padding: "0 10px" }}
                    disabled={savingDict}
                    onClick={() => void handleSaveDict()}
                  >
                    {savingDict ? "儲存中" : "儲存字典"}
                  </button>
                </div>
              </div>

              {dictRows.length === 0 ? (
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  尚無自訂詞條（例：SQL → S Q L、和弦 → ㄏㄜˊ ㄒㄧㄢˊ）
                </div>
              ) : (
                dictRows.map((row, idx) => (
                  <div
                    key={idx}
                    style={{ display: "flex", gap: 6, alignItems: "center" }}
                  >
                    <input
                      type="text"
                      placeholder="詞彙"
                      className="input-ctrl"
                      style={{ flex: 1, minWidth: 0 }}
                      value={row.term}
                      onChange={(e) =>
                        setDictRows((prev) =>
                          prev.map((r, i) =>
                            i === idx ? { ...r, term: e.target.value } : r,
                          ),
                        )
                      }
                    />
                    <input
                      type="text"
                      placeholder="讀音替換"
                      className="input-ctrl"
                      style={{ flex: 1, minWidth: 0 }}
                      value={row.reading}
                      onChange={(e) =>
                        setDictRows((prev) =>
                          prev.map((r, i) =>
                            i === idx ? { ...r, reading: e.target.value } : r,
                          ),
                        )
                      }
                    />
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label="移除詞條"
                      title="移除詞條"
                      onClick={() =>
                        setDictRows((prev) => prev.filter((_, i) => i !== idx))
                      }
                    >
                      <IconClose size={14} />
                    </button>
                  </div>
                ))
              )}
            </div>
          </>
        ) : (
          <>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
              }}
            >
              <span style={{ fontSize: 12, fontWeight: 600 }}>
                投影片腳本 ({slides.length} 頁)
              </span>
              <button
                type="button"
                className="icon-btn"
                style={{ width: 30, height: 30 }}
                aria-label="新增投影片"
                title="新增投影片"
                onClick={() =>
                  setSlides((prev) => [
                    ...prev,
                    {
                      slide_id: `P${String(prev.length + 1).padStart(2, "0")}`,
                      text: "",
                    },
                  ])
                }
              >
                <IconPlus size={14} />
              </button>
            </div>

            {slides.map((s, idx) => (
              <div
                key={idx}
                style={{
                  border: "1px solid var(--border)",
                  padding: 8,
                  display: "flex",
                  flexDirection: "column",
                  gap: 6,
                }}
              >
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <input
                    type="text"
                    className="input-ctrl"
                    style={{ width: 84, fontFamily: "var(--font-mono)" }}
                    value={s.slide_id}
                    onChange={(e) =>
                      setSlides((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, slide_id: e.target.value } : r,
                        ),
                      )
                    }
                  />
                  <span style={{ flex: 1 }} />
                  <button
                    type="button"
                    className="icon-btn"
                    style={{ width: 30, height: 30 }}
                    disabled={slides.length <= 1}
                    aria-label="移除投影片"
                    title="移除投影片"
                    onClick={() =>
                      setSlides((prev) => prev.filter((_, i) => i !== idx))
                    }
                  >
                    <IconClose size={14} />
                  </button>
                </div>
                <textarea
                  rows={2}
                  className="textarea-ctrl"
                  placeholder="輸入此頁旁白..."
                  value={s.text}
                  onChange={(e) =>
                    setSlides((prev) =>
                      prev.map((r, i) =>
                        i === idx ? { ...r, text: e.target.value } : r,
                      ),
                    )
                  }
                />
              </div>
            ))}

            <button
              type="button"
              className="action-btn action-btn-primary"
              disabled={deckBusy || !canSynth}
              onClick={() => void handleSynthesizeDeck()}
            >
              {deckBusy ? "批次合成中..." : "執行簡報批次合成"}
            </button>
            {!canSynth && (
              <div style={{ fontSize: 12, color: "var(--warn)" }}>
                僅 PUBLISHED 狀態聲線可執行簡報批次合成。
              </div>
            )}

            {activeProgress && (
              <div className="panel-box">
                <div style={{ fontSize: 12, fontWeight: 600 }}>
                  即時進度 (SSE): {activeProgress.completed_items}/
                  {activeProgress.total_items} · {activeProgress.status}
                </div>
                <div className="meter-bar-track">
                  <div
                    className="meter-bar-fill"
                    style={{
                      width: `${
                        activeProgress.total_items > 0
                          ? Math.round(
                              (activeProgress.completed_items /
                                activeProgress.total_items) *
                                100,
                            )
                          : 0
                      }%`,
                      background: "var(--accent)",
                    }}
                  />
                </div>
              </div>
            )}

            {deckResult && (
              <div className="panel-box">
                <div style={{ fontSize: 12, fontWeight: 600 }}>
                  批次結果 · 總時長 {deckResult.total_duration_sec.toFixed(2)}s
                </div>
                {deckResult.archive_url && (
                  <a
                    href={resolveBlobUrl(deckResult.archive_url)}
                    download={`${deckResult.job_id}.zip`}
                    className="action-btn action-btn-primary"
                    style={{ textDecoration: "none", justifyContent: "center" }}
                  >
                    下載完整 ZIP 音檔包
                  </a>
                )}
                {deckResult.items.map((item) => (
                  <div
                    key={item.item_id}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                      borderTop: "1px solid var(--border)",
                      paddingTop: 6,
                      fontSize: 12,
                    }}
                  >
                    <span style={{ fontFamily: "var(--font-mono)" }}>
                      {item.item_id} ({item.duration_sec.toFixed(2)}s)
                    </span>
                    <div style={{ display: "flex", gap: 6 }}>
                      <a
                        href={resolveBlobUrl(item.audio_url)}
                        download={`${item.item_id}.wav`}
                        className="action-btn"
                        style={{
                          height: 28,
                          fontSize: 12,
                          textDecoration: "none",
                        }}
                      >
                        WAV
                      </a>
                      {item.srt_url && (
                        <a
                          href={resolveBlobUrl(item.srt_url)}
                          download={`${item.item_id}.srt`}
                          className="action-btn"
                          style={{
                            height: 28,
                            fontSize: 12,
                            textDecoration: "none",
                          }}
                        >
                          SRT
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}

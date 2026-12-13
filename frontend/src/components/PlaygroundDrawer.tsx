"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  ApiError,
  fetchVoiceSamples,
  listVoiceCheckpoints,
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
  TrainingEngine,
  VoiceCheckpoint,
  VoiceProfile,
  VoiceSampleRecord,
} from "@/lib/types";
import { IconClose, IconPlus } from "./Icons";
import { PlaygroundDeckTab, type SlideRow } from "./PlaygroundDeckTab";
import {
  PlaygroundQualityPanels,
  type QualityPreset,
} from "./PlaygroundQualityPanels";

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
  requestedCheckpoint?: {
    voiceId: string;
    checkpointId: string;
    engine: TrainingEngine;
  } | null;
  onClose: () => void;
  onVoiceUpdated: (voice: VoiceProfile) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

interface DictRow {
  term: string;
  reading: string;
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
  requestedCheckpoint,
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
  const [samples, setSamples] = useState<VoiceSampleRecord[]>([]);
  const [totalPrompts, setTotalPrompts] = useState(0);
  const [selectedSampleId, setSelectedSampleId] = useState("");
  const [checkpoints, setCheckpoints] = useState<VoiceCheckpoint[]>([]);
  const [activeCheckpointId, setActiveCheckpointId] = useState<string | null>(null);
  const [selectedCheckpointMode, setSelectedCheckpointMode] = useState("");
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
    setSelectedSampleId("");
    setSelectedCheckpointMode("");
    setCheckpoints([]);
    setActiveCheckpointId(null);
    setSamples([]);
    setTotalPrompts(0);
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

  const activeVoiceId = voice?.voice_id ?? "";
  const activeVoiceUpdatedAt = voice?.updated_at ?? "";

  useEffect(() => {
    if (!activeVoiceId) return;
    let cancelled = false;
    fetchVoiceSamples(tenantId, activeVoiceId)
      .then((res) => {
        if (cancelled) return;
        setSamples(res.samples);
        setTotalPrompts(res.total_prompts);
        setSelectedSampleId((prev) =>
          prev && !res.samples.some((s) => s.sample_id === prev) ? "" : prev,
        );
      })
      .catch(() => {
        // Non-blocking: keep existing sample list if fetch fails
      });
    listVoiceCheckpoints(tenantId, activeVoiceId)
      .then((res) => {
        if (cancelled) return;
        setCheckpoints(res.checkpoints);
        setActiveCheckpointId(res.active_checkpoint_id);
      })
      .catch(() => {
        // Non-blocking: voice may have no checkpoints yet
      });
    return () => {
      cancelled = true;
    };
  }, [tenantId, activeVoiceId, activeVoiceUpdatedAt]);

  useEffect(() => {
    if (!requestedCheckpoint || requestedCheckpoint.voiceId !== activeVoiceId) return;
    setSelectedCheckpointMode(requestedCheckpoint.checkpointId);
    setEngine(requestedCheckpoint.engine);
  }, [requestedCheckpoint, activeVoiceId]);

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
      ...(engine ? { engine } : {}),
      checkpoint_id: selectedCheckpointMode ? selectedCheckpointMode : null,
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
        ...(selectedSampleId ? { sample_id: selectedSampleId } : {}),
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
        ...(selectedSampleId ? { sample_id: selectedSampleId } : {}),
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

        {provider === "http-worker" && (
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
              {Array.from(
                new Set([...availableEngines, "voxcpm2", "voxcpm1.5"]),
              ).map((eng) => (
                <option key={eng} value={eng}>
                  {eng}
                </option>
              ))}
            </select>
          </label>
        )}

        <label className="field">
          <span className="field-label">推論模式 / Checkpoint A/B 比較</span>
          <select
            className="select-ctrl"
            style={{ width: "100%", minWidth: 0 }}
            value={selectedCheckpointMode}
            onChange={(e) => {
              const mode = e.target.value;
              setSelectedCheckpointMode(mode);
              if (mode === "active") {
                const activeCkpt = checkpoints.find(
                  (c) => c.is_active || c.checkpoint_id === activeCheckpointId,
                );
                if (activeCkpt) setEngine(activeCkpt.engine);
              } else if (mode) {
                const target = checkpoints.find((c) => c.checkpoint_id === mode);
                if (target) setEngine(target.engine);
              }
            }}
          >
            <option value="">Zero-Shot 參考音 (checkpoint_id: null)</option>
            {activeCheckpointId && (
              <option value="active">
                啟用中 LoRA ({activeCheckpointId})
              </option>
            )}
            {checkpoints.map((c) => (
              <option key={c.checkpoint_id} value={c.checkpoint_id}>
                LoRA {c.checkpoint_id} ({c.engine}
                {c.is_active ? " · 已啟用" : ""})
              </option>
            ))}
          </select>
        </label>

        {samples.length > 0 && (
          <label className="field">
            <span className="field-label">語氣參考音（Style Prompt）</span>
            <select
              className="select-ctrl"
              style={{ width: "100%", minWidth: 0 }}
              value={selectedSampleId}
              onChange={(e) => setSelectedSampleId(e.target.value)}
            >
              <option value="">預設主基準音（自動）</option>
              {samples.map((s) => (
                <option key={s.sample_id} value={s.sample_id}>
                  {s.is_primary ? "★ " : ""}
                  {s.title}｜{s.style_tag} ({s.duration_sec.toFixed(1)}s)
                </option>
              ))}
            </select>
          </label>
        )}

        <PlaygroundQualityPanels
          voice={voice}
          sampleCount={samples.length}
          totalPrompts={totalPrompts}
          refTranscriptDraft={refTranscriptDraft}
          savingTranscript={savingTranscript}
          temperature={temperature}
          topP={topP}
          repetitionPenalty={repetitionPenalty}
          chunkLength={chunkLength}
          seedText={seedText}
          onChangeRefTranscript={setRefTranscriptDraft}
          onSaveRefTranscript={handleSaveRefTranscript}
          onApplyPreset={applyPreset}
          onChangeTemperature={setTemperature}
          onChangeTopP={setTopP}
          onChangeRepetitionPenalty={setRepetitionPenalty}
          onChangeChunkLength={setChunkLength}
          onChangeSeedText={setSeedText}
        />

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
                  合成結果 ({singleResult.provider} ·{" "}
                  {singleResult.checkpoint_id
                    ? `LoRA ${singleResult.checkpoint_id}`
                    : "Zero-Shot"}
                  )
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
          <PlaygroundDeckTab
            slides={slides}
            deckBusy={deckBusy}
            canSynth={canSynth}
            activeProgress={activeProgress}
            deckResult={deckResult}
            onChangeSlides={setSlides}
            onSynthesizeDeck={handleSynthesizeDeck}
          />
        )}
      </div>
    </aside>
  );
}

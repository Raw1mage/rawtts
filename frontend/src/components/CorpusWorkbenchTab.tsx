"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  bulkReviewVoiceSamples,
  createCorpusSnapshot,
  fetchVoiceSamples,
  listCorpusSnapshots,
  listLongAudioImports,
  patchVoiceSample,
  resolveBlobUrl,
} from "@/lib/api";
import type {
  CorpusSnapshot,
  JobProgressEvent,
  LongAudioImport,
  ReviewStatus,
  VoiceProfile,
  VoiceSampleRecord,
} from "@/lib/types";
import { CorpusImportPanel } from "./CorpusImportPanel";
import { CorpusSnapshotBar } from "./CorpusSnapshotBar";

interface CorpusWorkbenchTabProps {
  voices: VoiceProfile[];
  selectedVoiceId: string | null;
  tenantId: string;
  latestProgress: JobProgressEvent | null;
  onSelectVoiceId: (voiceId: string) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const REVIEW_FILTERS: Array<{ label: string; value: ReviewStatus | "" }> = [
  { label: "全部", value: "" },
  { label: "自動通過", value: "auto_approved" },
  { label: "待審閱", value: "needs_review" },
  { label: "已核准", value: "approved" },
  { label: "已剔除", value: "rejected" },
];

function reviewBadgeMeta(status?: ReviewStatus): { label: string; cls: string } {
  if (status === "approved") return { label: "已核准", cls: "badge badge-published" };
  if (status === "auto_approved") return { label: "自動通過", cls: "badge badge-preview" };
  if (status === "needs_review") return { label: "待審閱", cls: "badge badge-warn" };
  if (status === "rejected") return { label: "已剔除", cls: "badge badge-err" };
  return { label: "已核准", cls: "badge badge-published" };
}

function formatErr(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return `[${err.errorCode}] ${err.message}`;
  return err instanceof Error ? err.message : fallback;
}

export function CorpusWorkbenchTab({
  voices,
  selectedVoiceId,
  tenantId,
  latestProgress,
  onSelectVoiceId,
  onNotify,
}: CorpusWorkbenchTabProps) {
  const activeVoiceId = selectedVoiceId ?? voices[0]?.voice_id ?? "";

  const [imports, setImports] = useState<LongAudioImport[]>([]);
  const [importsError, setImportsError] = useState<string | null>(null);

  const [reviewFilter, setReviewFilter] = useState<ReviewStatus | "">("");
  const [importFilter, setImportFilter] = useState<string>("");
  const [samples, setSamples] = useState<VoiceSampleRecord[]>([]);
  const [loadingSamples, setLoadingSamples] = useState(false);
  const [samplesError, setSamplesError] = useState<string | null>(null);
  const [visibleLimit, setVisibleLimit] = useState(100);

  const [approvedSummary, setApprovedSummary] = useState({ count: 0, durationSec: 0 });
  const [transcriptDrafts, setTranscriptDrafts] = useState<Record<string, string>>({});
  const [savingSampleIds, setSavingSampleIds] = useState<Record<string, boolean>>({});
  const [audioErrors, setAudioErrors] = useState<Record<string, string>>({});
  const [bulkBusy, setBulkBusy] = useState(false);

  const [snapshots, setSnapshots] = useState<CorpusSnapshot[]>([]);
  const [loadingSnapshots, setLoadingSnapshots] = useState(false);
  const [snapshotsError, setSnapshotsError] = useState<string | null>(null);
  const [signedUrlsBySnap, setSignedUrlsBySnap] = useState<
    Record<string, Record<string, string | null | undefined>>
  >({});
  const [includePromptBank, setIncludePromptBank] = useState(true);
  const [freezing, setFreezing] = useState(false);

  const lastHandledProgressSeqRef = useRef<number>(-1);

  const loadImports = useCallback(async (voiceId: string) => {
    if (!voiceId) return;
    try {
      const items = await listLongAudioImports(tenantId, voiceId);
      setImports(items);
      setImportsError(null);
    } catch (err) {
      setImportsError(formatErr(err, "載入匯入紀錄失敗"));
    }
  }, [tenantId]);

  const loadApprovedSummary = useCallback(async (voiceId: string) => {
    if (!voiceId) return;
    try {
      const res = await fetchVoiceSamples(tenantId, voiceId);
      const approved = res.samples.filter(
        (s) => !s.review_status || s.review_status === "approved" || s.review_status === "auto_approved",
      );
      const durationSec = approved.reduce((acc, s) => acc + (s.duration_sec || 0), 0);
      setApprovedSummary({ count: approved.length, durationSec });
    } catch {
      // Summary refresh failure should not block main table error reporting
    }
  }, [tenantId]);

  const loadSamples = useCallback(
    async (voiceId: string, reviewStatus: ReviewStatus | "", sourceImportId: string) => {
      if (!voiceId) return;
      setLoadingSamples(true);
      try {
        const res = await fetchVoiceSamples(tenantId, voiceId, {
          reviewStatus,
          sourceImportId: sourceImportId || undefined,
        });
        setSamples(res.samples);
        setSamplesError(null);
        setTranscriptDrafts((prev) => {
          const next = { ...prev };
          for (const s of res.samples) {
            if (!(s.sample_id in next)) {
              next[s.sample_id] = s.transcript;
            }
          }
          return next;
        });
        if (!reviewStatus && !sourceImportId) {
          const approved = res.samples.filter(
            (s) => !s.review_status || s.review_status === "approved" || s.review_status === "auto_approved",
          );
          setApprovedSummary({
            count: approved.length,
            durationSec: approved.reduce((acc, s) => acc + (s.duration_sec || 0), 0),
          });
        } else {
          void loadApprovedSummary(voiceId);
        }
      } catch (err) {
        setSamplesError(formatErr(err, "載入語料片段失敗"));
      } finally {
        setLoadingSamples(false);
      }
    },
    [tenantId, loadApprovedSummary],
  );

  const loadSnapshots = useCallback(async (voiceId: string) => {
    if (!voiceId) return;
    setLoadingSnapshots(true);
    try {
      const items = await listCorpusSnapshots(tenantId, voiceId);
      setSnapshots(items);
      setSnapshotsError(null);
    } catch (err) {
      setSnapshotsError(formatErr(err, "載入語料快照失敗"));
    } finally {
      setLoadingSnapshots(false);
    }
  }, [tenantId]);

  useEffect(() => {
    if (!activeVoiceId) return;
    setTranscriptDrafts({});
    setAudioErrors({});
    setVisibleLimit(100);
    void loadImports(activeVoiceId);
    void loadSnapshots(activeVoiceId);
  }, [activeVoiceId, loadImports, loadSnapshots]);

  useEffect(() => {
    if (!activeVoiceId) return;
    void loadSamples(activeVoiceId, reviewFilter, importFilter);
  }, [activeVoiceId, reviewFilter, importFilter, loadSamples]);

  useEffect(() => {
    if (!latestProgress || latestProgress.voice_id !== activeVoiceId) return;
    if (latestProgress.kind !== "corpus_prep") return;
    if (latestProgress.progress_seq === lastHandledProgressSeqRef.current) return;
    lastHandledProgressSeqRef.current = latestProgress.progress_seq;

    if (
      latestProgress.status === "ok" ||
      latestProgress.status === "empty" ||
      latestProgress.status === "failed" ||
      latestProgress.status === "indeterminate"
    ) {
      void loadImports(activeVoiceId);
      void loadSamples(activeVoiceId, reviewFilter, importFilter);
    }
  }, [latestProgress, activeVoiceId, reviewFilter, importFilter, loadImports, loadSamples]);

  const activeJobProgress = useMemo(() => {
    if (!latestProgress || latestProgress.voice_id !== activeVoiceId) return null;
    if (latestProgress.kind !== "corpus_prep") return null;
    return latestProgress;
  }, [latestProgress, activeVoiceId]);

  const hasRunningImport = useMemo(
    () =>
      imports.some((imp) => imp.status === "queued" || imp.status === "running") ||
      activeJobProgress?.status === "queued" ||
      activeJobProgress?.status === "running",
    [imports, activeJobProgress],
  );

  const handlePatchSample = async (
    sample: VoiceSampleRecord,
    payload: { transcript?: string; review_status?: ReviewStatus },
  ) => {
    setSavingSampleIds((prev) => ({ ...prev, [sample.sample_id]: true }));
    try {
      const res = await patchVoiceSample(tenantId, activeVoiceId, sample.sample_id, payload);
      setSamples((prev) =>
        prev.map((item) => (item.sample_id === sample.sample_id ? res.sample : item)),
      );
      setTranscriptDrafts((prev) => ({
        ...prev,
        [sample.sample_id]: res.sample.transcript,
      }));
      await loadApprovedSummary(activeVoiceId);
      if (payload.review_status && reviewFilter && payload.review_status !== reviewFilter) {
        setSamples((prev) => prev.filter((item) => item.sample_id !== sample.sample_id));
      }
      onNotify("已更新語料片段");
    } catch (err) {
      onNotify(formatErr(err, "更新片段失敗"), true);
    } finally {
      setSavingSampleIds((prev) => ({ ...prev, [sample.sample_id]: false }));
    }
  };

  const handleBulkApprove = async () => {
    if (!activeVoiceId) return;
    setBulkBusy(true);
    try {
      const res = await bulkReviewVoiceSamples(tenantId, activeVoiceId, {
        source_import_id: importFilter || undefined,
        min_snr_db: 22.0,
        min_asr_confidence: 0.75,
        target_status: "approved",
      });
      onNotify(`已批次核准 ${res.updated_count} 筆高信心片段`);
      await loadSamples(activeVoiceId, reviewFilter, importFilter);
    } catch (err) {
      onNotify(formatErr(err, "批次核准失敗"), true);
    } finally {
      setBulkBusy(false);
    }
  };

  const handleFreezeSnapshot = async () => {
    if (!activeVoiceId) return;
    setFreezing(true);
    try {
      const res = await createCorpusSnapshot(tenantId, activeVoiceId, {
        include_prompt_bank: includePromptBank,
        val_split_ratio: 0.1,
      });
      setSignedUrlsBySnap((prev) => ({
        ...prev,
        [res.snapshot.snapshot_id]: res.signed_urls,
      }));
      setSnapshots((prev) => [res.snapshot, ...prev]);
      onNotify(`已凍結訓練語料快照 ${res.snapshot.snapshot_id}`);
    } catch (err) {
      onNotify(formatErr(err, "凍結訓練語料失敗"), true);
    } finally {
      setFreezing(false);
    }
  };

  if (voices.length === 0) {
    return (
      <div className="corpus-workbench">
        <div className="corpus-section">
          <div className="cell-subline">尚無聲線資料，請先切換至「聲線列表」建立聲線後再進行長語音語料匯入。</div>
        </div>
      </div>
    );
  }

  const displayedSamples = samples.slice(0, visibleLimit);

  return (
    <div className="corpus-workbench">
      <CorpusImportPanel
        voices={voices}
        activeVoiceId={activeVoiceId}
        tenantId={tenantId}
        imports={imports}
        importsError={importsError}
        activeJobProgress={activeJobProgress}
        hasRunningImport={hasRunningImport}
        onSelectVoiceId={onSelectVoiceId}
        onImportCreated={() => loadImports(activeVoiceId)}
        onNotify={onNotify}
      />

      <div className="corpus-filter-bar">
        <div className="corpus-upload-row">
          <div className="corpus-filter-tabs" role="tablist" aria-label="語料審閱狀態篩選">
            {REVIEW_FILTERS.map((f) => (
              <button
                key={f.value || "all"}
                type="button"
                role="tab"
                aria-selected={reviewFilter === f.value}
                className={`corpus-filter-tab ${reviewFilter === f.value ? "is-active" : ""}`}
                onClick={() => setReviewFilter(f.value)}
              >
                {f.label}
              </button>
            ))}
          </div>

          {imports.length > 0 && (
            <select
              className="select-ctrl"
              aria-label="依匯入批次篩選"
              value={importFilter}
              onChange={(e) => setImportFilter(e.target.value)}
            >
              <option value="">全部匯入批次</option>
              {imports.map((imp) => (
                <option key={imp.import_id} value={imp.import_id}>
                  {imp.filename} ({imp.import_id})
                </option>
              ))}
            </select>
          )}
        </div>

        <button
          type="button"
          className="action-btn"
          disabled={bulkBusy}
          onClick={() => void handleBulkApprove()}
        >
          {bulkBusy ? "處理中..." : "批次核准高信心片段"}
        </button>
      </div>

      <div className="table-wrap">
        <table className="voice-grid">
          <thead>
            <tr>
              <th>片段 / 試聽</th>
              <th className="col-hide-mobile">音質 / ASR 信心</th>
              <th>繁中逐字稿</th>
              <th className="col-hide-mobile">審閱狀態</th>
              <th className="nowrap-cell">操作</th>
            </tr>
          </thead>
          <tbody>
            {samplesError ? (
              <tr>
                <td colSpan={5} style={{ textAlign: "center", color: "var(--err)", padding: 16 }}>
                  {samplesError}
                </td>
              </tr>
            ) : loadingSamples && samples.length === 0 ? (
              <tr>
                <td colSpan={5} style={{ textAlign: "center", color: "var(--text-muted)", padding: 20 }}>
                  載入語料片段中...
                </td>
              </tr>
            ) : displayedSamples.length === 0 ? (
              <tr>
                <td colSpan={5} style={{ textAlign: "center", color: "var(--text-muted)", padding: 20 }}>
                  目前篩選條件下無語料片段
                </td>
              </tr>
            ) : (
              displayedSamples.map((sample) => {
                const draft = transcriptDrafts[sample.sample_id] ?? sample.transcript;
                const isDirty = draft !== sample.transcript;
                const isSaving = Boolean(savingSampleIds[sample.sample_id]);
                const badge = reviewBadgeMeta(sample.review_status);
                const confPct =
                  sample.asr_confidence != null
                    ? `${Math.round(sample.asr_confidence * 100)}%`
                    : "—";

                return (
                  <tr key={sample.sample_id}>
                    <td style={{ minWidth: 180 }}>
                      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <span style={{ fontWeight: 600, fontSize: 12 }}>
                          {sample.title || sample.sample_id}
                        </span>
                        <audio
                          className="corpus-audio"
                          controls
                          preload="none"
                          src={resolveBlobUrl(sample.audio_url)}
                          onError={() =>
                            setAudioErrors((prev) => ({
                              ...prev,
                              [sample.sample_id]: "音訊載入失敗（請檢查網路或檔案）",
                            }))
                          }
                        />
                        {audioErrors[sample.sample_id] && (
                          <span style={{ fontSize: 11, color: "var(--err)" }}>
                            {audioErrors[sample.sample_id]}
                          </span>
                        )}
                        <span className="cell-subline mobile-subline">
                          {badge.label} · {sample.duration_sec.toFixed(1)}s · SNR{" "}
                          {sample.snr_db.toFixed(1)}dB · 信心 {confPct}
                        </span>
                      </div>
                    </td>

                    <td className="col-hide-mobile nowrap-cell">
                      <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                        <span>
                          {sample.duration_sec.toFixed(1)}s · SNR {sample.snr_db.toFixed(1)} dB
                        </span>
                        <span className="cell-subline">
                          {sample.lufs.toFixed(1)} LUFS · 信心 {confPct}
                          {sample.speaker_label ? ` · ${sample.speaker_label}` : ""}
                        </span>
                      </div>
                    </td>

                    <td style={{ minWidth: 200 }}>
                      <textarea
                        className="corpus-transcript-input"
                        rows={2}
                        aria-label={`逐字稿 ${sample.sample_id}`}
                        value={draft}
                        onChange={(e) => {
                          const val = e.target.value;
                          setTranscriptDrafts((prev) => ({
                            ...prev,
                            [sample.sample_id]: val,
                          }));
                        }}
                      />
                    </td>

                    <td className="col-hide-mobile nowrap-cell">
                      <span className={badge.cls}>{badge.label}</span>
                    </td>

                    <td className="nowrap-cell">
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {isDirty && (
                          <button
                            type="button"
                            className="action-btn action-btn-primary"
                            disabled={isSaving}
                            onClick={() =>
                              void handlePatchSample(sample, { transcript: draft })
                            }
                          >
                            儲存
                          </button>
                        )}
                        <button
                          type="button"
                          className="action-btn"
                          disabled={isSaving || sample.review_status === "approved"}
                          onClick={() =>
                            void handlePatchSample(sample, {
                              review_status: "approved",
                              ...(isDirty ? { transcript: draft } : {}),
                            })
                          }
                        >
                          核准
                        </button>
                        <button
                          type="button"
                          className="action-btn action-btn-danger"
                          disabled={isSaving || sample.review_status === "rejected"}
                          onClick={() =>
                            void handlePatchSample(sample, { review_status: "rejected" })
                          }
                        >
                          剔除
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {samples.length > visibleLimit && (
        <div style={{ padding: "8px 14px", borderBottom: "1px solid var(--border)" }}>
          <button
            type="button"
            className="action-btn"
            onClick={() => setVisibleLimit((prev) => prev + 100)}
          >
            載入更多（已顯示 {displayedSamples.length} / {samples.length} 筆）
          </button>
        </div>
      )}

      <CorpusSnapshotBar
        approvedCount={approvedSummary.count}
        approvedDurationSec={approvedSummary.durationSec}
        includePromptBank={includePromptBank}
        freezing={freezing}
        loadingSnapshots={loadingSnapshots}
        snapshotsError={snapshotsError}
        snapshots={snapshots}
        signedUrlsBySnap={signedUrlsBySnap}
        onChangeIncludePromptBank={setIncludePromptBank}
        onFreeze={() => void handleFreezeSnapshot()}
      />
    </div>
  );
}

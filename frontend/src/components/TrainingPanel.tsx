"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  activateVoiceCheckpoint,
  ApiError,
  cancelTrainingJob,
  deleteVoiceCheckpoint,
  getTrainingJobEventsUrl,
  listCorpusSnapshots,
  listTrainingJobs,
  listVoiceCheckpoints,
  startTrainingJob,
} from "@/lib/api";
import type {
  CorpusSnapshot,
  TrainingEngine,
  TrainingJobRecord,
  TrainingProviderName,
  VoiceCheckpoint,
  VoiceProfile,
} from "@/lib/types";
import { CheckpointTable } from "./CheckpointTable";

interface TrainingPanelProps {
  voices: VoiceProfile[];
  selectedVoiceId: string | null;
  tenantId: string;
  onSelectVoiceId: (voiceId: string) => void;
  onVoiceUpdated: (voice: VoiceProfile) => void;
  onOpenABTest: (voiceId: string, checkpointId: string, engine: TrainingEngine) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const TERMINAL_JOB_STATUSES = new Set([
  "ok",
  "completed",
  "failed",
  "cancelled",
  "empty",
  "not-run",
  "indeterminate",
]);

function formatErr(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return `[${err.errorCode}] ${err.message}`;
  return err instanceof Error ? err.message : fallback;
}

function jobBadgeClass(status: string): string {
  if (status === "ok" || status === "completed") return "badge badge-published";
  if (status === "running" || status === "queued" || status === "evicting" || status === "restoring") {
    return "badge badge-preview";
  }
  if (status === "cancelled" || status === "not-run") return "badge badge-warn";
  if (status === "failed" || status === "indeterminate") return "badge badge-err";
  return "badge";
}

export function TrainingPanel({
  voices,
  selectedVoiceId,
  tenantId,
  onSelectVoiceId,
  onVoiceUpdated,
  onOpenABTest,
  onNotify,
}: TrainingPanelProps) {
  const activeVoiceId = selectedVoiceId ?? voices[0]?.voice_id ?? "";
  const activeVoice = useMemo(
    () => voices.find((v) => v.voice_id === activeVoiceId) ?? null,
    [voices, activeVoiceId],
  );
  const hasConsent = Boolean(
    activeVoice?.consent_verified_at && activeVoice?.consent_audio_key,
  );

  const [snapshots, setSnapshots] = useState<CorpusSnapshot[]>([]);
  const [snapshotsError, setSnapshotsError] = useState<string | null>(null);
  const [selectedSnapshotId, setSelectedSnapshotId] = useState("");
  const [engine, setEngine] = useState<TrainingEngine>("voxcpm2");
  const [provider, setProvider] = useState<TrainingProviderName>("http-worker");
  const [allowEvictPinned, setAllowEvictPinned] = useState(false);

  const [loraRank, setLoraRank] = useState(32);
  const [maxSteps, setMaxSteps] = useState(200);
  const [learningRate, setLearningRate] = useState(0.0001);
  const [batchSize, setBatchSize] = useState(1);
  const [maxDurationSecs, setMaxDurationSecs] = useState(3600);
  const [submitting, setSubmitting] = useState(false);

  const [jobs, setJobs] = useState<TrainingJobRecord[]>([]);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [cancellingJobId, setCancellingJobId] = useState<string | null>(null);

  const [checkpoints, setCheckpoints] = useState<VoiceCheckpoint[]>([]);
  const [activeCheckpointId, setActiveCheckpointId] = useState<string | null>(null);
  const [checkpointsError, setCheckpointsError] = useState<string | null>(null);
  const [ckptBusyId, setCkptBusyId] = useState<string | null>(null);

  const loadAll = useCallback(
    async (voiceId: string) => {
      if (!voiceId) return;
      const [snapRes, jobRes, ckptRes] = await Promise.allSettled([
        listCorpusSnapshots(tenantId, voiceId),
        listTrainingJobs(tenantId, voiceId),
        listVoiceCheckpoints(tenantId, voiceId),
      ]);

      if (snapRes.status === "fulfilled") {
        setSnapshots(snapRes.value);
        setSnapshotsError(null);
        setSelectedSnapshotId((prev) =>
          prev && snapRes.value.some((s) => s.snapshot_id === prev)
            ? prev
            : (snapRes.value[0]?.snapshot_id ?? ""),
        );
      } else {
        setSnapshotsError(formatErr(snapRes.reason, "載入語料快照失敗"));
      }

      if (jobRes.status === "fulfilled") {
        setJobs(jobRes.value);
        setJobsError(null);
      } else {
        setJobsError(formatErr(jobRes.reason, "載入訓練紀錄失敗"));
      }

      if (ckptRes.status === "fulfilled") {
        setCheckpoints(ckptRes.value.checkpoints);
        setActiveCheckpointId(ckptRes.value.active_checkpoint_id);
        setCheckpointsError(null);
      } else {
        setCheckpointsError(formatErr(ckptRes.reason, "載入權重清單失敗"));
      }
    },
    [tenantId],
  );

  useEffect(() => {
    if (!activeVoiceId) return;
    void loadAll(activeVoiceId);
  }, [activeVoiceId, loadAll]);

  const activeJob = useMemo(
    () => jobs.find((j) => !TERMINAL_JOB_STATUSES.has(j.status)) ?? null,
    [jobs],
  );
  const activeJobId = activeJob?.job_id ?? null;

  useEffect(() => {
    if (!activeJobId || !activeVoiceId) return;
    const es = new EventSource(getTrainingJobEventsUrl(activeJobId));

    const handleProgress = (raw: string) => {
      try {
        const ev = JSON.parse(raw) as Partial<TrainingJobRecord> & {
          job_id?: string;
          status?: string;
        };
        setJobs((prev) =>
          prev.map((j) =>
            j.job_id === activeJobId
              ? {
                  ...j,
                  status: (ev.status as TrainingJobRecord["status"]) ?? j.status,
                  stage: ev.stage ?? j.stage,
                  step: ev.step ?? j.step,
                  total_steps: ev.total_steps ?? j.total_steps,
                  epoch: ev.epoch ?? j.epoch,
                  loss: ev.loss !== undefined ? ev.loss : j.loss,
                  val_loss: ev.val_loss !== undefined ? ev.val_loss : j.val_loss,
                  vram_peak_mb:
                    ev.vram_peak_mb !== undefined ? ev.vram_peak_mb : j.vram_peak_mb,
                  progress_seq: ev.progress_seq ?? j.progress_seq,
                  error_code: ev.error_code ?? j.error_code,
                  error_message: ev.error_message ?? j.error_message,
                }
              : j,
          ),
        );
        if (ev.status && TERMINAL_JOB_STATUSES.has(ev.status)) {
          es.close();
          void loadAll(activeVoiceId);
        }
      } catch {
        // Ignore malformed SSE payload
      }
    };

    es.addEventListener("job_progress", (e) =>
      handleProgress((e as MessageEvent<string>).data),
    );
    es.onmessage = (e) => handleProgress(e.data);
    es.onerror = () => {
      // Browser EventSource reconnects automatically unless closed
    };

    return () => {
      es.close();
    };
  }, [activeJobId, activeVoiceId, loadAll]);

  const handleStartTraining = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeVoiceId || !selectedSnapshotId) return;
    setSubmitting(true);
    try {
      const res = await startTrainingJob(tenantId, activeVoiceId, {
        snapshot_id: selectedSnapshotId,
        engine,
        provider,
        allow_evict_pinned: provider === "http-worker" ? allowEvictPinned : false,
        hyperparams: {
          lora_rank: loraRank,
          max_steps: maxSteps,
          learning_rate: learningRate,
          batch_size: batchSize,
          max_duration_secs: maxDurationSecs,
        },
      });
      onNotify(`已啟動 LoRA 訓練任務 (${res.job_id})`);
      await loadAll(activeVoiceId);
    } catch (err) {
      onNotify(formatErr(err, "啟動訓練失敗"), true);
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    setCancellingJobId(jobId);
    try {
      await cancelTrainingJob(tenantId, activeVoiceId, jobId);
      onNotify(`已送出中止訓練請求 (${jobId})`);
      await loadAll(activeVoiceId);
    } catch (err) {
      onNotify(formatErr(err, "中止訓練失敗"), true);
    } finally {
      setCancellingJobId(null);
    }
  };

  const handleActivateCheckpoint = async (ckpt: VoiceCheckpoint) => {
    setCkptBusyId(ckpt.checkpoint_id);
    try {
      const res = await activateVoiceCheckpoint(
        tenantId,
        activeVoiceId,
        ckpt.checkpoint_id,
      );
      onVoiceUpdated(res.voice);
      setActiveCheckpointId(res.checkpoint.checkpoint_id);
      onNotify(`已啟用權重 ${ckpt.checkpoint_id}`);
      await loadAll(activeVoiceId);
    } catch (err) {
      onNotify(formatErr(err, "啟用權重失敗"), true);
    } finally {
      setCkptBusyId(null);
    }
  };

  const handleDeleteCheckpoint = async (ckpt: VoiceCheckpoint) => {
    if (
      typeof window !== "undefined" &&
      !window.confirm(`確定要刪除權重「${ckpt.checkpoint_id}」嗎？`)
    ) {
      return;
    }
    setCkptBusyId(ckpt.checkpoint_id);
    try {
      await deleteVoiceCheckpoint(tenantId, activeVoiceId, ckpt.checkpoint_id);
      onNotify(`已刪除權重 ${ckpt.checkpoint_id}`);
      await loadAll(activeVoiceId);
    } catch (err) {
      onNotify(formatErr(err, "刪除權重失敗"), true);
    } finally {
      setCkptBusyId(null);
    }
  };

  if (voices.length === 0) {
    return (
      <div className="corpus-workbench">
        <div className="corpus-section">
          <div className="cell-subline">
            尚無聲線資料，請先切換至「聲線列表」建立聲線並完成語音授權與語料凍結。
          </div>
        </div>
      </div>
    );
  }

  const latestJob = activeJob ?? jobs[0] ?? null;
  const pct =
    latestJob && latestJob.total_steps > 0
      ? Math.min(100, Math.round((latestJob.step / latestJob.total_steps) * 100))
      : 0;

  return (
    <div className="corpus-workbench">
      <section className="corpus-section" aria-label="開始 LoRA 訓練">
        <div className="corpus-section-head">
          <div className="corpus-upload-row">
            <span className="corpus-section-title">開始 LoRA 訓練</span>
            <select
              className="select-ctrl"
              aria-label="選擇訓練目標聲線"
              value={activeVoiceId}
              onChange={(e) => onSelectVoiceId(e.target.value)}
            >
              {voices.map((v) => (
                <option key={v.voice_id} value={v.voice_id}>
                  {v.display_name} ({v.voice_id})
                </option>
              ))}
            </select>
          </div>
          <span className={hasConsent ? "badge badge-published" : "badge badge-err"}>
            {hasConsent ? "語音授權已驗證" : "缺少語音授權（無法訓練）"}
          </span>
        </div>

        {!hasConsent && (
          <div style={{ fontSize: 12, color: "var(--err)" }}>
            此聲線尚未完成說話人授權錄音（consent_verified_at 為空），後端將拒絕訓練（409 CONSENT_MISSING）。
          </div>
        )}

        {snapshotsError ? (
          <div style={{ fontSize: 12, color: "var(--err)" }}>{snapshotsError}</div>
        ) : snapshots.length === 0 ? (
          <div className="cell-subline">
            尚無凍結語料快照，請先於「語料工作台」凍結至少 60 秒的訓練語料。
          </div>
        ) : null}

        <form onSubmit={(e) => void handleStartTraining(e)} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="training-grid-form">
            <label className="field">
              <span className="field-label">語料快照 (Snapshot)</span>
              <select
                className="select-ctrl"
                value={selectedSnapshotId}
                onChange={(e) => setSelectedSnapshotId(e.target.value)}
              >
                {snapshots.map((s) => (
                  <option key={s.snapshot_id} value={s.snapshot_id}>
                    {s.snapshot_id} ({s.clip_count} 筆 · {s.total_duration_sec.toFixed(1)}s)
                  </option>
                ))}
              </select>
            </label>

            <label className="field">
              <span className="field-label">訓練底模 (Engine)</span>
              <select
                className="select-ctrl"
                value={engine}
                onChange={(e) => setEngine(e.target.value as TrainingEngine)}
              >
                <option value="voxcpm2">voxcpm2（預設 48kHz · 3090 已驗證）</option>
                <option value="voxcpm1.5">voxcpm1.5</option>
              </select>
            </label>

            <label className="field">
              <span className="field-label">算力節點 (Provider)</span>
              <select
                className="select-ctrl"
                value={provider}
                onChange={(e) => setProvider(e.target.value as TrainingProviderName)}
              >
                <option value="http-worker">http-worker（本機 RTX 3090 分時訓練）</option>
                <option value="dginfra-batch">dginfra-batch（雲端不中斷 GPU）</option>
                <option value="mock">mock（離線測試）</option>
              </select>
            </label>
          </div>

          {provider === "http-worker" && (
            <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12 }}>
              <input
                type="checkbox"
                checked={allowEvictPinned}
                onChange={(e) => setAllowEvictPinned(e.target.checked)}
              />
              <span>
                授權暫停線上推理（allow_evict_pinned，訓後自動還原 Qwen3-VL-8B 與 CosyVoice2）
              </span>
            </label>
          )}

          <div className="training-grid-form">
            <label className="field">
              <span className="field-label">LoRA Rank</span>
              <input
                type="number"
                className="input-ctrl"
                min={4}
                max={128}
                value={loraRank}
                onChange={(e) => setLoraRank(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">Max Steps</span>
              <input
                type="number"
                className="input-ctrl"
                min={50}
                max={5000}
                value={maxSteps}
                onChange={(e) => setMaxSteps(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">Learning Rate</span>
              <input
                type="number"
                className="input-ctrl"
                step="0.00001"
                value={learningRate}
                onChange={(e) => setLearningRate(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">Batch Size</span>
              <input
                type="number"
                className="input-ctrl"
                min={1}
                max={16}
                value={batchSize}
                onChange={(e) => setBatchSize(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span className="field-label">Max Duration (s)</span>
              <input
                type="number"
                className="input-ctrl"
                min={300}
                max={14400}
                value={maxDurationSecs}
                onChange={(e) => setMaxDurationSecs(Number(e.target.value))}
              />
            </label>
          </div>

          <div className="corpus-upload-row">
            <button
              type="submit"
              className="action-btn action-btn-primary"
              disabled={
                submitting ||
                !hasConsent ||
                !selectedSnapshotId ||
                Boolean(activeJob) ||
                (provider === "http-worker" && !allowEvictPinned)
              }
            >
              {submitting ? "啟動中..." : "開始 LoRA 訓練"}
            </button>
            {activeJob && (
              <span className="cell-subline">
                目前已有進行中的訓練任務（{activeJob.job_id}）
              </span>
            )}
          </div>
        </form>
      </section>

      <section className="corpus-section" aria-label="訓練進度監控">
        <div className="corpus-section-head">
          <span className="corpus-section-title">訓練進度監控 (SSE)</span>
          {latestJob && !TERMINAL_JOB_STATUSES.has(latestJob.status) && (
            <button
              type="button"
              className="action-btn action-btn-danger"
              disabled={cancellingJobId === latestJob.job_id}
              onClick={() => void handleCancelJob(latestJob.job_id)}
            >
              {cancellingJobId === latestJob.job_id ? "中止中..." : "中止訓練"}
            </button>
          )}
        </div>

        {jobsError ? (
          <div style={{ fontSize: 12, color: "var(--err)" }}>{jobsError}</div>
        ) : !latestJob ? (
          <div className="cell-subline">尚無訓練任務紀錄。</div>
        ) : (
          <div className="panel-box" style={{ padding: 10 }}>
            <div className="corpus-section-head">
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span className={jobBadgeClass(latestJob.status)}>{latestJob.status}</span>
                {latestJob.stage && <span className="badge">{latestJob.stage}</span>}
                <span style={{ fontSize: 12, fontWeight: 600 }}>
                  {latestJob.job_id} · {latestJob.engine} ({latestJob.provider})
                </span>
              </div>
              <span className="cell-subline">
                Step {latestJob.step} / {latestJob.total_steps || "?"} ({pct}%)
              </span>
            </div>

            <div className="training-progress-track">
              <div className="training-progress-fill" style={{ width: `${pct}%` }} />
            </div>

            <div className="cell-subline">
              Epoch {latestJob.epoch} · Loss{" "}
              {latestJob.loss != null ? latestJob.loss.toFixed(4) : "—"} · Val Loss{" "}
              {latestJob.val_loss != null ? latestJob.val_loss.toFixed(4) : "—"} · VRAM Peak{" "}
              {latestJob.vram_peak_mb != null ? `${latestJob.vram_peak_mb} MiB` : "—"}
            </div>

            {latestJob.error_message && (
              <div style={{ fontSize: 12, color: "var(--err)" }}>
                [{latestJob.error_code ?? "ERROR"}] {latestJob.error_message}
              </div>
            )}
          </div>
        )}
      </section>

      <CheckpointTable
        checkpoints={checkpoints}
        activeCheckpointId={activeCheckpointId}
        checkpointsError={checkpointsError}
        ckptBusyId={ckptBusyId}
        onActivate={(ckpt) => void handleActivateCheckpoint(ckpt)}
        onOpenABTest={(checkpointId, ckptEngine) =>
          onOpenABTest(activeVoiceId, checkpointId, ckptEngine)
        }
        onDelete={(ckpt) => void handleDeleteCheckpoint(ckpt)}
      />
    </div>
  );
}

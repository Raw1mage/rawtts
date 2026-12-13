"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  fetchVoiceSamples,
  getJobEventsUrl,
  getSingingJob,
  listSingingCovers,
  listSongGenerations,
} from "@/lib/api";
import type {
  SingingJobRecord,
  VoiceProfile,
  VoiceSampleRecord,
} from "@/lib/types";
import { SingingCoverForm } from "./SingingCoverForm";
import { SingingJobsTable } from "./SingingJobsTable";
import { SongComposerForm } from "./SongComposerForm";

interface SingingStudioTabProps {
  voices: VoiceProfile[];
  selectedVoiceId: string | null;
  tenantId: string;
  onSelectVoiceId: (voiceId: string) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const TERMINAL_STATUSES = new Set([
  "ok",
  "empty",
  "failed",
  "indeterminate",
  "cancelled",
  "not-run",
  "completed",
]);

const COVER_STAGE_STEPS = [
  { key: "queued", label: "排隊中 queued" },
  { key: "separating", label: "人聲伴奏分離 separating" },
  { key: "aligning", label: "音高對齊 aligning" },
  { key: "converting", label: "歌聲轉換 converting" },
  { key: "mixing", label: "混音母帶 mixing" },
  { key: "done", label: "完成" },
];

const SONG_BASE_STAGE_STEPS = [
  { key: "queued", label: "排隊中 queued" },
  { key: "composing", label: "歌詞成曲 composing" },
  { key: "done", label: "完成" },
];

const SONG_CLONED_STAGE_STEPS = [
  { key: "queued", label: "排隊中 queued" },
  { key: "composing", label: "歌詞成曲 composing" },
  { key: "separating", label: "人聲伴奏分離 separating" },
  { key: "aligning", label: "音高對齊 aligning" },
  { key: "converting", label: "歌聲轉換 converting" },
  { key: "mixing", label: "混音母帶 mixing" },
  { key: "done", label: "完成" },
];

function getStageSteps(job: SingingJobRecord | null) {
  if (!job) return COVER_STAGE_STEPS;
  if (job.mode === "base_only") return SONG_BASE_STAGE_STEPS;
  if (job.mode === "voice_cloned") return SONG_CLONED_STAGE_STEPS;
  return COVER_STAGE_STEPS;
}

function resolveStageStepIndex(
  job: SingingJobRecord | null,
  steps: Array<{ key: string; label: string }>,
): number {
  if (!job) return 0;
  if (TERMINAL_STATUSES.has(job.status)) return steps.length - 1;
  const st = (job.stage ?? "").toLowerCase();
  const findIdx = (key: string) => steps.findIndex((s) => s.key === key);
  if (st.includes("mix")) return Math.max(0, findIdx("mixing"));
  if (st.includes("convert") || st.includes("svc")) return Math.max(0, findIdx("converting"));
  if (st.includes("align")) return Math.max(0, findIdx("aligning"));
  if (st.includes("separat") || st.includes("roformer")) return Math.max(0, findIdx("separating"));
  if (st.includes("compos")) return Math.max(0, findIdx("composing"));
  return 0;
}

function statusBadgeClass(status: string): string {
  if (status === "ok" || status === "completed") return "badge badge-published";
  if (status === "running" || status === "queued") return "badge badge-preview";
  if (status === "empty") return "badge badge-warn";
  if (status === "failed" || status === "indeterminate") return "badge badge-err";
  return "badge";
}

function statusLabel(status: string, stage: string | null): string {
  if (status === "ok") return "完成 ok";
  if (status === "empty") return "純伴奏 empty";
  if (status === "failed") return "失敗 failed";
  if (status === "indeterminate") return "逾時 indeterminate";
  return stage ? `${status} (${stage})` : status;
}

function formatErr(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return `[${err.errorCode}] ${err.message}`;
  return err instanceof Error ? err.message : fallback;
}

export function SingingStudioTab({
  voices,
  selectedVoiceId,
  tenantId,
  onSelectVoiceId,
  onNotify,
}: SingingStudioTabProps) {
  const activeVoiceId = selectedVoiceId ?? voices[0]?.voice_id ?? "";
  const activeVoice = useMemo(
    () => voices.find((v) => v.voice_id === activeVoiceId) ?? null,
    [voices, activeVoiceId],
  );
  const hasConsent = Boolean(
    activeVoice?.consent_verified_at && activeVoice?.consent_audio_key,
  );

  const [studioMode, setStudioMode] = useState<"cover" | "compose">("cover");
  const [samples, setSamples] = useState<VoiceSampleRecord[]>([]);

  const [jobs, setJobs] = useState<SingingJobRecord[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);

  const loadVoiceData = useCallback(
    async (voiceId: string) => {
      if (!voiceId) return;
      setLoadingJobs(true);
      const [coversRes, songsRes, samplesRes] = await Promise.allSettled([
        listSingingCovers(tenantId, voiceId),
        listSongGenerations(tenantId, voiceId),
        fetchVoiceSamples(tenantId, voiceId),
      ]);

      const merged: SingingJobRecord[] = [];
      const errors: string[] = [];
      if (coversRes.status === "fulfilled") {
        merged.push(...coversRes.value.jobs);
      } else {
        errors.push(formatErr(coversRes.reason, "載入 AI 翻唱紀錄失敗"));
      }
      if (songsRes.status === "fulfilled") {
        merged.push(...songsRes.value.jobs);
      } else {
        errors.push(formatErr(songsRes.reason, "載入歌詞成曲紀錄失敗"));
      }

      if (merged.length > 0 || errors.length === 0) {
        const seen = new Set<string>();
        const deduped = merged
          .filter((j) => {
            if (seen.has(j.singing_job_id)) return false;
            seen.add(j.singing_job_id);
            return true;
          })
          .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
        setJobs(deduped);
        setJobsError(errors.length > 0 ? errors.join("；") : null);
      } else {
        setJobsError(errors.join("；"));
      }

      if (samplesRes.status === "fulfilled") {
        const approved = samplesRes.value.samples.filter(
          (s) =>
            !s.review_status ||
            s.review_status === "approved" ||
            s.review_status === "auto_approved",
        );
        setSamples(approved);
      }
      setLoadingJobs(false);
    },
    [tenantId],
  );

  useEffect(() => {
    if (!activeVoiceId) return;
    void loadVoiceData(activeVoiceId);
  }, [activeVoiceId, loadVoiceData]);

  const activeJob = useMemo(
    () => jobs.find((j) => !TERMINAL_STATUSES.has(j.status)) ?? null,
    [jobs],
  );
  const activeSingingJobId = activeJob?.singing_job_id ?? null;
  const activeBusJobId = activeJob?.job_id ?? null;

  useEffect(() => {
    if (!activeBusJobId || !activeSingingJobId || !activeVoiceId) return;
    const es = new EventSource(getJobEventsUrl(activeBusJobId));

    const handleProgress = (raw: string) => {
      try {
        const ev = JSON.parse(raw) as {
          status?: string;
          stage?: string | null;
          progress_seq?: number;
          error_code?: string | null;
          error_message?: string | null;
        };
        setJobs((prev) =>
          prev.map((j) => {
            if (j.singing_job_id !== activeSingingJobId) return j;
            if (
              typeof ev.progress_seq === "number" &&
              ev.progress_seq < j.progress_seq
            ) {
              return j;
            }
            return {
              ...j,
              status: (ev.status as SingingJobRecord["status"]) ?? j.status,
              stage: ev.stage !== undefined ? ev.stage : j.stage,
              progress_seq: ev.progress_seq ?? j.progress_seq,
              error_code: ev.error_code ?? j.error_code,
              error_message: ev.error_message ?? j.error_message,
            };
          }),
        );
        if (ev.status && TERMINAL_STATUSES.has(ev.status)) {
          es.close();
          void getSingingJob(tenantId, activeSingingJobId)
            .then((fresh) => {
              setJobs((prev) =>
                prev.map((j) =>
                  j.singing_job_id === activeSingingJobId
                    ? { ...j, ...fresh }
                    : j,
                ),
              );
            })
            .catch(() => {
              void loadVoiceData(activeVoiceId);
            });
        }
      } catch {
        // Ignore malformed SSE frame
      }
    };

    es.addEventListener("job_progress", (e) =>
      handleProgress((e as MessageEvent<string>).data),
    );
    es.onmessage = (e) => handleProgress(e.data);

    return () => {
      es.close();
    };
  }, [activeBusJobId, activeSingingJobId, activeVoiceId, tenantId, loadVoiceData]);

  if (voices.length === 0) {
    return (
      <div className="corpus-workbench">
        <div className="corpus-section">
          <div className="cell-subline">
            尚無聲線資料，請先切換至「聲線列表」建立聲線並完成語音授權。
          </div>
        </div>
      </div>
    );
  }

  const latestJob = activeJob ?? jobs[0] ?? null;
  const stageSteps = getStageSteps(latestJob);
  const stageIdx = resolveStageStepIndex(latestJob, stageSteps);

  return (
    <div className="corpus-workbench">
      <section className="corpus-section" aria-label="AI 翻唱與歌詞成曲">
        <div className="corpus-section-head">
          <div className="corpus-upload-row">
            <div className="corpus-filter-tabs" role="tablist" aria-label="歌唱模式切換">
              <button
                type="button"
                role="tab"
                aria-selected={studioMode === "cover"}
                className={`corpus-filter-tab ${studioMode === "cover" ? "is-active" : ""}`}
                onClick={() => setStudioMode("cover")}
              >
                AI 翻唱
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={studioMode === "compose"}
                className={`corpus-filter-tab ${studioMode === "compose" ? "is-active" : ""}`}
                onClick={() => setStudioMode("compose")}
              >
                歌詞成曲
              </button>
            </div>
            <select
              className="select-ctrl"
              aria-label="選擇翻唱目標聲線"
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
            {hasConsent ? "語音授權已驗證" : "缺少語音授權（無法翻唱）"}
          </span>
        </div>

        <div className="panel-box" style={{ padding: "8px 10px", fontSize: 12 }}>
          支援免錄清唱 Zero-Shot 翻唱：直接沿用現有 10–30 秒說話參考音即可開始；補錄 15–30
          秒乾聲清唱可進一步提升高音表現。
        </div>

        {studioMode === "compose" ? (
          <SongComposerForm
            tenantId={tenantId}
            voiceId={activeVoiceId}
            hasConsent={hasConsent}
            samples={samples}
            onCreated={() => loadVoiceData(activeVoiceId)}
            onNotify={onNotify}
          />
        ) : (
          <SingingCoverForm
            tenantId={tenantId}
            voiceId={activeVoiceId}
            hasConsent={hasConsent}
            samples={samples}
            onCreated={() => loadVoiceData(activeVoiceId)}
            onNotify={onNotify}
          />
        )}
      </section>

      {latestJob && (
        <section className="corpus-section" aria-label="AI 翻唱階段進度">
          <div className="corpus-section-head">
            <span className="corpus-section-title">翻唱進度 (SSE)</span>
            <span className={statusBadgeClass(latestJob.status)}>
              {statusLabel(latestJob.status, latestJob.stage)}
            </span>
          </div>
          <div className="corpus-stage-bar" role="status" aria-live="polite">
            {stageSteps.map((step, idx) => {
              const cls =
                idx < stageIdx
                  ? "corpus-stage-step is-done"
                  : idx === stageIdx
                    ? "corpus-stage-step is-active"
                    : "corpus-stage-step";
              return (
                <span key={step.key} className={cls}>
                  {step.label}
                </span>
              );
            })}
          </div>
          {latestJob.error_message && (
            <div style={{ fontSize: 12, color: "var(--err)" }}>
              [{latestJob.error_code ?? "ERROR"}] {latestJob.error_message}
            </div>
          )}
        </section>
      )}

      <SingingJobsTable
        jobs={jobs}
        loadingJobs={loadingJobs}
        jobsError={jobsError}
        statusBadgeClass={statusBadgeClass}
        statusLabel={statusLabel}
      />
    </div>
  );
}

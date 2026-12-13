"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  createSingingCover,
  fetchVoiceSamples,
  getJobEventsUrl,
  getSingingJob,
  listSingingCovers,
} from "@/lib/api";
import type {
  SingingJobRecord,
  SingingPitchMode,
  SingingProviderName,
  VoiceProfile,
  VoiceSampleRecord,
} from "@/lib/types";
import { SingingJobsTable } from "./SingingJobsTable";

interface SingingStudioTabProps {
  voices: VoiceProfile[];
  selectedVoiceId: string | null;
  tenantId: string;
  onSelectVoiceId: (voiceId: string) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const MAX_SONG_BYTES = 100 * 1024 * 1024;
const TERMINAL_STATUSES = new Set([
  "ok",
  "empty",
  "failed",
  "indeterminate",
  "cancelled",
  "not-run",
  "completed",
]);

const STAGE_STEPS = [
  { key: "queued", label: "排隊中 queued" },
  { key: "separating", label: "人聲伴奏分離 separating" },
  { key: "aligning", label: "音高對齊 aligning" },
  { key: "converting", label: "歌聲轉換 converting" },
  { key: "mixing", label: "混音母帶 mixing" },
  { key: "done", label: "完成" },
];

function resolveStageStepIndex(job: SingingJobRecord | null): number {
  if (!job) return 0;
  if (TERMINAL_STATUSES.has(job.status)) return STAGE_STEPS.length - 1;
  const st = (job.stage ?? "").toLowerCase();
  if (st.includes("mix")) return 4;
  if (st.includes("convert") || st.includes("svc")) return 3;
  if (st.includes("align")) return 2;
  if (st.includes("separat") || st.includes("roformer")) return 1;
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

  const [songFile, setSongFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [samples, setSamples] = useState<VoiceSampleRecord[]>([]);
  const [selectedSampleId, setSelectedSampleId] = useState("");
  const [pitchMode, setPitchMode] = useState<SingingPitchMode>("auto");
  const [semiToneShift, setSemiToneShift] = useState(0);
  const [vocalGainDb, setVocalGainDb] = useState(0);
  const [instrumentalGainDb, setInstrumentalGainDb] = useState(0);
  const [provider, setProvider] = useState<SingingProviderName>("http-worker");
  const [submitting, setSubmitting] = useState(false);

  const [jobs, setJobs] = useState<SingingJobRecord[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);

  const loadVoiceData = useCallback(
    async (voiceId: string) => {
      if (!voiceId) return;
      setLoadingJobs(true);
      const [jobsRes, samplesRes] = await Promise.allSettled([
        listSingingCovers(tenantId, voiceId),
        fetchVoiceSamples(tenantId, voiceId),
      ]);

      if (jobsRes.status === "fulfilled") {
        setJobs(jobsRes.value.jobs);
        setJobsError(null);
      } else {
        setJobsError(formatErr(jobsRes.reason, "載入 AI 翻唱紀錄失敗"));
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
    setSelectedSampleId("");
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
    if (!activeVoiceId || !songFile) return;
    setSubmitting(true);
    try {
      const form = new FormData();
      form.append("file", songFile, songFile.name);
      if (selectedSampleId) {
        form.append("sample_id", selectedSampleId);
      }
      form.append("pitch_shift_mode", pitchMode);
      form.append("semi_tone_shift", String(pitchMode === "manual" ? semiToneShift : 0));
      form.append("vocal_gain_db", String(vocalGainDb));
      form.append("instrumental_gain_db", String(instrumentalGainDb));
      form.append("provider", provider);

      const res = await createSingingCover(tenantId, activeVoiceId, form);
      setSongFile(null);
      setFileError(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      onNotify(`已建立 AI 翻唱任務 (${res.singing_job_id})`);
      await loadVoiceData(activeVoiceId);
    } catch (err) {
      onNotify(formatErr(err, "啟動 AI 翻唱失敗"), true);
    } finally {
      setSubmitting(false);
    }
  };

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
  const stageIdx = resolveStageStepIndex(latestJob);

  return (
    <div className="corpus-workbench">
      <section className="corpus-section" aria-label="AI 翻唱設定與上傳">
        <div className="corpus-section-head">
          <div className="corpus-upload-row">
            <span className="corpus-section-title">AI 翻唱</span>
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
            <span className="cell-subline">支援 WAV / MP3 / M4A / FLAC，上限 100 MiB</span>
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
            {STAGE_STEPS.map((step, idx) => {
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

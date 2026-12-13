"use client";

import React, { useRef, useState } from "react";
import { ApiError, createLongAudioImport } from "@/lib/api";
import type {
  AsrProviderName,
  JobProgressEvent,
  LongAudioImport,
  VoiceProfile,
} from "@/lib/types";

interface CorpusImportPanelProps {
  voices: VoiceProfile[];
  activeVoiceId: string;
  tenantId: string;
  imports: LongAudioImport[];
  importsError: string | null;
  activeJobProgress: JobProgressEvent | null;
  hasRunningImport: boolean;
  onSelectVoiceId: (voiceId: string) => void;
  onImportCreated: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

const PIPELINE_STAGES = [
  "擷取音軌",
  "VAD 切段",
  "音質品管",
  "繁中轉寫",
  "待審閱",
];

function resolveStageIndex(progress: JobProgressEvent | null): number {
  if (!progress) return 0;
  const stage = (progress.stage ?? "").toLowerCase();
  if (stage.includes("extract") || stage.includes("ffmpeg") || stage.includes("decode")) return 0;
  if (stage.includes("vad") || stage.includes("segment")) return 1;
  if (stage.includes("qc") || stage.includes("quality") || stage.includes("ingest")) return 2;
  if (stage.includes("asr") || stage.includes("transcrib")) return 3;
  if (progress.status === "ok" || stage.includes("done") || stage.includes("review")) return 4;
  return Math.min(3, Math.max(0, progress.progress_seq));
}

function importBadgeClass(status: string): string {
  if (status === "ok") return "badge badge-published";
  if (status === "running" || status === "queued") return "badge badge-preview";
  if (status === "empty") return "badge badge-warn";
  if (status === "failed" || status === "indeterminate") return "badge badge-err";
  return "badge";
}

export function CorpusImportPanel({
  voices,
  activeVoiceId,
  tenantId,
  imports,
  importsError,
  activeJobProgress,
  hasRunningImport,
  onSelectVoiceId,
  onImportCreated,
  onNotify,
}: CorpusImportPanelProps) {
  const [mediaFile, setMediaFile] = useState<File | null>(null);
  const [asrProvider, setAsrProvider] = useState<AsrProviderName>("faster-whisper");
  const [enableDiarization, setEnableDiarization] = useState(false);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const stageIndex = resolveStageIndex(activeJobProgress);

  const handleUploadImport = async () => {
    if (!activeVoiceId || !mediaFile) return;
    setUploading(true);
    try {
      const res = await createLongAudioImport(tenantId, activeVoiceId, {
        mediaFile,
        asrProvider,
        enableDiarization,
      });
      setMediaFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      onNotify(`已建立長語音匯入任務 (${res.import_id})`);
      await onImportCreated();
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? `[${err.errorCode}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "長語音匯入失敗";
      onNotify(msg, true);
    } finally {
      setUploading(false);
    }
  };

  return (
    <section className="corpus-section" aria-label="長語音語料匯入">
      <div className="corpus-section-head">
        <div className="corpus-upload-row">
          <span className="corpus-section-title">長語音語料匯入</span>
          <select
            className="select-ctrl"
            aria-label="選擇目標聲線"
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
        <span className="cell-subline">支援 5–60 分鐘 WAV / MP3 / M4A / FLAC / MP4</span>
      </div>

      <div className="corpus-upload-row">
        <input
          ref={fileInputRef}
          type="file"
          accept=".wav,.mp3,.m4a,.flac,.mp4,.mov,audio/*,video/mp4,video/quicktime"
          aria-label="選擇長語音或影片檔"
          onChange={(e) => setMediaFile(e.target.files?.[0] ?? null)}
        />
        <select
          className="select-ctrl"
          aria-label="ASR 轉寫引擎"
          value={asrProvider}
          onChange={(e) => setAsrProvider(e.target.value as AsrProviderName)}
        >
          <option value="faster-whisper">faster-whisper (預設繁中)</option>
          <option value="whisperx">whisperx (含對齊/分離)</option>
          <option value="mock">mock (離線測試)</option>
        </select>
        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
          <input
            type="checkbox"
            checked={enableDiarization}
            onChange={(e) => setEnableDiarization(e.target.checked)}
          />
          <span>語者分離</span>
        </label>
        <button
          type="button"
          className="action-btn action-btn-primary"
          disabled={!mediaFile || uploading}
          onClick={() => void handleUploadImport()}
        >
          {uploading ? "上傳中..." : "匯入長語音"}
        </button>
      </div>

      {(hasRunningImport || activeJobProgress) && (
        <div className="corpus-stage-bar" role="status" aria-live="polite">
          {PIPELINE_STAGES.map((label, idx) => {
            const cls =
              idx < stageIndex
                ? "corpus-stage-step is-done"
                : idx === stageIndex
                  ? "corpus-stage-step is-active"
                  : "corpus-stage-step";
            return (
              <span key={label} className={cls}>
                {label}
              </span>
            );
          })}
          {activeJobProgress && activeJobProgress.total_items > 0 && (
            <span className="cell-subline">
              進度 {activeJobProgress.completed_items}/{activeJobProgress.total_items}
            </span>
          )}
        </div>
      )}

      {importsError ? (
        <div style={{ fontSize: 12, color: "var(--err)" }}>{importsError}</div>
      ) : (
        imports.length > 0 && (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {imports.slice(0, 4).map((imp) => (
              <div
                key={imp.import_id}
                style={{
                  border: "1px solid var(--border)",
                  padding: "4px 8px",
                  fontSize: 12,
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                }}
              >
                <span className={importBadgeClass(imp.status)}>{imp.status}</span>
                <span>{imp.filename}</span>
                <span className="cell-subline">
                  {imp.total_clips} 段 ({imp.approved_clips} 通過 / {imp.rejected_clips} 剔除)
                </span>
                {imp.error_message && (
                  <span style={{ color: "var(--err)" }}>{imp.error_message}</span>
                )}
              </div>
            ))}
          </div>
        )
      )}
    </section>
  );
}

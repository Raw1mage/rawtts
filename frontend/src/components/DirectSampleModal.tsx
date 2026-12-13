"use client";

import React, { useEffect, useRef, useState } from "react";
import type { VoiceProfile } from "@/lib/types";
import {
  inspectWavFile,
  type LiveAudioTelemetry,
  WebAudioWavRecorder,
} from "@/lib/wav-recorder";
import { GuidedPromptBankTab } from "./GuidedPromptBankTab";
import {
  DEFAULT_TRAINING_SCRIPT_LINES,
  DEFAULT_TRAINING_SCRIPT_TEXT,
  SingleFileUploadTab,
} from "./SingleFileUploadTab";

export { DEFAULT_TRAINING_SCRIPT_LINES, DEFAULT_TRAINING_SCRIPT_TEXT };

export type WorkbenchTab = "free_record" | "script_record" | "guided" | "upload";

const WORKBENCH_TABS: { id: WorkbenchTab; label: string }[] = [
  { id: "free_record", label: "無稿直錄" },
  { id: "script_record", label: "照稿朗讀" },
  { id: "guided", label: "題組錄製（8 題）" },
  { id: "upload", label: "上傳音檔" },
];

interface DirectSampleModalProps {
  voice: VoiceProfile;
  tenantId: string;
  onClose: () => void;
  onUploaded: (voice: VoiceProfile) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const INITIAL_TELEMETRY: LiveAudioTelemetry = {
  durationSec: 0,
  peakDbfs: -96,
  rmsDbfs: -96,
  noiseFloorDbfs: -96,
  snrDb: 0,
  clipping: false,
  waveform: [],
};

export function DirectSampleModal({
  voice,
  tenantId,
  onClose,
  onUploaded,
  onNotify,
}: DirectSampleModalProps) {
  const [activeTab, setActiveTab] = useState<WorkbenchTab>("free_record");
  const [recording, setRecording] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [sampleActionBusy, setSampleActionBusy] = useState(false);
  const [telemetry, setTelemetry] =
    useState<LiveAudioTelemetry>(INITIAL_TELEMETRY);
  const [audioBlob, setAudioBlob] = useState<Blob | null>(null);
  const [audioLabel, setAudioLabel] = useState<string>("");
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const recorderRef = useRef<WebAudioWavRecorder | null>(null);
  const previewUrlRef = useRef<string | null>(null);
  previewUrlRef.current = previewUrl;

  useEffect(() => {
    return () => {
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current);
      if (recorderRef.current) {
        void recorderRef.current.stop().catch(() => {});
        recorderRef.current = null;
      }
    };
  }, []);

  function clearLocalAudio() {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    setAudioBlob(null);
    setAudioLabel("");
    setPreviewUrl(null);
    setTelemetry(INITIAL_TELEMETRY);
    setErrorMsg(null);
  }

  function setSampleBlob(blob: Blob, label: string) {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    setAudioBlob(blob);
    setAudioLabel(label);
    setPreviewUrl(URL.createObjectURL(blob));
    setErrorMsg(null);
  }

  function switchTab(nextTab: WorkbenchTab) {
    if (recording || submitting || sampleActionBusy || nextTab === activeTab) {
      return;
    }
    clearLocalAudio();
    setActiveTab(nextTab);
  }

  async function handleStartRecord() {
    setErrorMsg(null);
    clearLocalAudio();
    const recorder = new WebAudioWavRecorder();
    recorderRef.current = recorder;
    try {
      await recorder.start((t) => setTelemetry(t));
      setRecording(true);
    } catch (err) {
      recorderRef.current = null;
      setErrorMsg(err instanceof Error ? err.message : "無法啟動麥克風錄音");
    }
  }

  async function handleStopRecord() {
    const recorder = recorderRef.current;
    if (!recorder) return;
    try {
      const recorded = await recorder.stop();
      setSampleBlob(
        recorded.blob,
        `麥克風錄音 · ${recorded.metrics.durationSec.toFixed(1)}s`,
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "停止錄音失敗");
    } finally {
      recorderRef.current = null;
      setRecording(false);
    }
  }

  async function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    try {
      const inspected = await inspectWavFile(file);
      setSampleBlob(
        file,
        `${file.name} (${inspected.metrics.durationSec.toFixed(1)}s · ${(file.size / 1024).toFixed(0)} KB)`,
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "WAV 檔案格式無效");
    }
  }

  const busy = recording || submitting || sampleActionBusy;

  return (
    <div
      className="modal-backdrop"
      onClick={() => {
        if (!busy) onClose();
      }}
    >
      <div
        className="modal-panel modal-panel-wide"
        style={{ maxHeight: "92dvh", display: "flex", flexDirection: "column" }}
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="錄音與音檔上傳"
      >
        <div className="modal-head">
          <span>語音錄製工作台 — {voice.display_name}</span>
          <button
            type="button"
            className="action-btn"
            disabled={busy}
            onClick={onClose}
          >
            關閉
          </button>
        </div>

        <div className="drawer-tabs" role="tablist" aria-label="錄製與上傳模式">
          {WORKBENCH_TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={`drawer-tab ${activeTab === tab.id ? "drawer-tab-active" : ""}`}
              disabled={busy}
              onClick={() => switchTab(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div
          className="modal-body"
          style={{ flex: "1 1 auto", minHeight: 460, overflowY: "auto" }}
        >
          {activeTab === "guided" ? (
            <GuidedPromptBankTab
              voice={voice}
              tenantId={tenantId}
              recording={recording}
              submitting={submitting}
              sampleActionBusy={sampleActionBusy}
              telemetry={telemetry}
              audioBlob={audioBlob}
              audioLabel={audioLabel}
              previewUrl={previewUrl}
              errorMsg={errorMsg}
              onSetSubmitting={setSubmitting}
              onSetSampleActionBusy={setSampleActionBusy}
              onSetError={setErrorMsg}
              onClearLocalAudio={clearLocalAudio}
              onStartRecord={handleStartRecord}
              onStopRecord={handleStopRecord}
              onFileChange={handleFileChange}
              onUploaded={onUploaded}
              onNotify={onNotify}
              onClose={onClose}
            />
          ) : (
            <SingleFileUploadTab
              mode={activeTab}
              voice={voice}
              tenantId={tenantId}
              recording={recording}
              submitting={submitting}
              telemetry={telemetry}
              audioBlob={audioBlob}
              audioLabel={audioLabel}
              previewUrl={previewUrl}
              errorMsg={errorMsg}
              onSetSubmitting={setSubmitting}
              onSetError={setErrorMsg}
              onStartRecord={handleStartRecord}
              onStopRecord={handleStopRecord}
              onFileChange={handleFileChange}
              onUploaded={onUploaded}
              onNotify={onNotify}
              onClose={onClose}
            />
          )}
        </div>
      </div>
    </div>
  );
}

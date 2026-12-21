"use client";

import React, { useCallback, useEffect, useState } from "react";
import { IconPlus } from "@/components/Icons";
import { InviteModal } from "@/components/InviteModal";
import { PlaygroundDrawer } from "@/components/PlaygroundDrawer";
import { StudioHeader } from "@/components/StudioHeader";
import { CreateVoiceModal } from "@/components/StudioModals";
import { DirectSampleModal } from "@/components/DirectSampleModal";
import { CorpusWorkbenchTab } from "@/components/CorpusWorkbenchTab";
import { SingingStudioTab } from "@/components/SingingStudioTab";
import { MeetingStudioTab } from "@/components/MeetingStudioTab";
import { TrainingPanel } from "@/components/TrainingPanel";
import { VoiceTable } from "@/components/VoiceTable";
import {
  ApiError,
  deleteVoice,
  createVoice,
  createVoiceInvite,
  fetchHealth,
  listVoices,
  loadStoredTenant,
  publishVoice,
} from "@/lib/api";
import { type SseConnectionState, subscribeJobEvents } from "@/lib/sse";
import type {
  HealthResponse,
  InviteCreateResponse,
  JobProgressEvent,
  LanguageTag,
  TrainingEngine,
  VoiceProfile,
  VoiceStatus,
} from "@/lib/types";

interface ToastItem {
  id: number;
  message: string;
  isError: boolean;
}

const STATUS_FILTERS: Array<{ label: string; value: VoiceStatus | "" }> = [
  { label: "全部狀態", value: "" },
  { label: "DRAFT", value: "DRAFT" },
  { label: "PREVIEW_READY", value: "PREVIEW_READY" },
  { label: "PUBLISHED", value: "PUBLISHED" },
  { label: "ARCHIVED", value: "ARCHIVED" },
];

export default function StudioPage() {
  const [tenantId, setTenantId] = useState("default");
  const [hydrated, setHydrated] = useState(false);

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [sseState, setSseState] = useState<SseConnectionState>("idle");
  const [latestProgress, setLatestProgress] =
    useState<JobProgressEvent | null>(null);

  const [voices, setVoices] = useState<VoiceProfile[]>([]);
  const [statusFilter, setStatusFilter] = useState<VoiceStatus | "">("");
  const [loadingVoices, setLoadingVoices] = useState(false);

  const [selectedVoiceId, setSelectedVoiceId] = useState<string | null>(null);
  const [workspaceTab, setWorkspaceTab] = useState<
    "voices" | "corpus" | "training" | "singing" | "meeting"
  >("voices");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [requestedCheckpoint, setRequestedCheckpoint] = useState<{
    voiceId: string;
    checkpointId: string;
    engine: TrainingEngine;
  } | null>(null);

  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newLang, setNewLang] = useState<LanguageTag>("zh-TW-en-mix");
  const [newSpeed, setNewSpeed] = useState(1.0);
  const [creatingVoice, setCreatingVoice] = useState(false);

  const [inviteTarget, setInviteTarget] = useState<VoiceProfile | null>(null);
  const [sampleTarget, setSampleTarget] = useState<VoiceProfile | null>(null);
  const [inviteResult, setInviteResult] = useState<InviteCreateResponse | null>(
    null,
  );
  const [inviteBusy, setInviteBusy] = useState(false);

  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const notify = useCallback((message: string, isError = false) => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToasts((prev) => [...prev.slice(-3), { id, message, isError }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4500);
  }, []);

  const loadHealth = useCallback(async () => {
    try {
      const h = await fetchHealth();
      setHealth(h);
      setHealthError(null);
    } catch (err) {
      setHealthError(
        err instanceof Error ? err.message : "無法連線至 RawTTS 後端",
      );
    }
  }, []);

  const loadVoices = useCallback(
    async (activeTenant: string, filter: VoiceStatus | "") => {
      setLoadingVoices(true);
      try {
        const items = await listVoices(activeTenant, filter);
        setVoices(items);
      } catch (err) {
        const msg =
          err instanceof ApiError
            ? `[${err.errorCode}] ${err.message}`
            : "載入聲線失敗";
        notify(msg, true);
      } finally {
        setLoadingVoices(false);
      }
    },
    [notify],
  );

  useEffect(() => {
    const storedTenant = loadStoredTenant();
    setTenantId(storedTenant);
    setHydrated(true);
    void loadHealth();
  }, [loadHealth]);

  useEffect(() => {
    if (!hydrated) return;
    void loadVoices(tenantId, statusFilter);
  }, [hydrated, tenantId, statusFilter, loadVoices]);

  useEffect(() => {
    if (!hydrated) {
      return;
    }
    return subscribeJobEvents({
      tenantId,
      onStateChange: setSseState,
      onProgress: (ev) => {
        setLatestProgress(ev);
        if (ev.status === "ok" || ev.status === "failed") {
          void loadVoices(tenantId, statusFilter);
        }
      },
    });
  }, [hydrated, tenantId, statusFilter, loadVoices]);

  const selectedVoice =
    voices.find((v) => v.voice_id === selectedVoiceId) ?? null;

  const handleCreateVoice = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) {
      notify("請輸入聲線名稱", true);
      return;
    }
    setCreatingVoice(true);
    try {
      const created = await createVoice(tenantId, {
        display_name: newName.trim(),
        language_tags: [newLang],
        default_speed: newSpeed,
      });
      setVoices((prev) => [created, ...prev]);
      setCreateModalOpen(false);
      setNewName("");
      setSampleTarget(created);
      notify(`已建立聲線 ${created.display_name}，請直接錄音或上傳音檔`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "建立聲線失敗";
      notify(msg, true);
    } finally {
      setCreatingVoice(false);
    }
  };

  const handlePublish = async (voice: VoiceProfile) => {
    try {
      const res = await publishVoice(tenantId, voice.voice_id);
      setVoices((prev) =>
        prev.map((v) => (v.voice_id === res.voice.voice_id ? res.voice : v)),
      );
      notify(`已發布 ${res.voice.display_name} (v${res.release_version})`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "發布失敗";
      notify(msg, true);
    }
  };

  const handleDelete = async (voice: VoiceProfile) => {
    if (
      typeof window !== "undefined" &&
      !window.confirm(`確定要永久刪除聲線「${voice.display_name}」嗎？`)
    ) {
      return;
    }
    try {
      await deleteVoice(tenantId, voice.voice_id);
      setVoices((prev) => prev.filter((v) => v.voice_id !== voice.voice_id));
      if (selectedVoiceId === voice.voice_id) {
        setDrawerOpen(false);
        setSelectedVoiceId(null);
      }
      notify(`已刪除 ${voice.display_name}`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "刪除失敗";
      notify(msg, true);
    }
  };

  const handleCreateInvite = async (ttlHours: number, promptScript: string[]) => {
    if (!inviteTarget) return;
    setInviteBusy(true);
    try {
      const res = await createVoiceInvite(
        tenantId,
        inviteTarget.voice_id,
        { ttl_hours: ttlHours, prompt_script: promptScript },
      );
      setInviteResult(res);
      notify("已產生錄音邀請連結");
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "產生邀請失敗";
      notify(msg, true);
    } finally {
      setInviteBusy(false);
    }
  };

  return (
    <div className="studio-shell">
      <StudioHeader
        health={health}
        healthError={healthError}
        sseState={sseState}
        drawerOpen={drawerOpen && Boolean(selectedVoice)}
        onToggleDrawer={() => {
          if (!selectedVoice && voices.length > 0) {
            setSelectedVoiceId(voices[0].voice_id);
            setDrawerOpen(true);
          } else {
            setDrawerOpen((prev) => !prev);
          }
        }}
        onRefresh={() => {
          void loadHealth();
          void loadVoices(tenantId, statusFilter);
        }}
      />

      <div className="workspace-main">
        <main className="registry-pane">
          <div className="toolbar-row">
            <div className="toolbar-group">
              <div className="workspace-switch" role="tablist" aria-label="工作區切換">
                <button
                  type="button"
                  role="tab"
                  aria-selected={workspaceTab === "voices"}
                  className={`workspace-switch-btn ${workspaceTab === "voices" ? "is-active" : ""}`}
                  onClick={() => setWorkspaceTab("voices")}
                >
                  聲線列表
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={workspaceTab === "corpus"}
                  className={`workspace-switch-btn ${workspaceTab === "corpus" ? "is-active" : ""}`}
                  onClick={() => setWorkspaceTab("corpus")}
                >
                  語料工作台
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={workspaceTab === "training"}
                  className={`workspace-switch-btn ${workspaceTab === "training" ? "is-active" : ""}`}
                  onClick={() => setWorkspaceTab("training")}
                >
                  模型訓練
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={workspaceTab === "singing"}
                  className={`workspace-switch-btn ${workspaceTab === "singing" ? "is-active" : ""}`}
                  onClick={() => setWorkspaceTab("singing")}
                >
                  AI 翻唱
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={workspaceTab === "meeting"}
                  className={`workspace-switch-btn ${workspaceTab === "meeting" ? "is-active" : ""}`}
                  onClick={() => setWorkspaceTab("meeting")}
                >
                  會議實錄
                </button>
              </div>
              {workspaceTab === "voices" && (
                <>
                  <select
                    className="select-ctrl"
                    aria-label="篩選聲線狀態"
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value as VoiceStatus | "")}
                  >
                    {STATUS_FILTERS.map((opt) => (
                      <option key={opt.value || "all"} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                  <span className="cell-subline">
                    共 {voices.length} 筆 · 租戶 {tenantId}
                  </span>
                </>
              )}
            </div>

            <div className="toolbar-group">
              <button
                type="button"
                className="action-btn action-btn-primary"
                onClick={() => setCreateModalOpen(true)}
              >
                <IconPlus size={14} />
                <span>新增聲線</span>
              </button>
            </div>
          </div>

          {workspaceTab === "voices" ? (
            <VoiceTable
              voices={voices}
              selectedVoiceId={selectedVoiceId}
              loading={loadingVoices}
              onSelectVoice={(voice) => {
                setSelectedVoiceId(voice.voice_id);
                setDrawerOpen(true);
              }}
              onOpenSample={(voice) => setSampleTarget(voice)}
              onOpenCorpus={(voice) => {
                setSelectedVoiceId(voice.voice_id);
                setWorkspaceTab("corpus");
              }}
              onOpenTraining={(voice) => {
                setSelectedVoiceId(voice.voice_id);
                setWorkspaceTab("training");
              }}
              onOpenSinging={(voice) => {
                setSelectedVoiceId(voice.voice_id);
                setWorkspaceTab("singing");
              }}
              onPublishVoice={(voice) => void handlePublish(voice)}
              onDeleteVoice={(voice) => void handleDelete(voice)}
            />
          ) : workspaceTab === "corpus" ? (
            <CorpusWorkbenchTab
              voices={voices}
              selectedVoiceId={selectedVoiceId}
              tenantId={tenantId}
              latestProgress={latestProgress}
              onSelectVoiceId={setSelectedVoiceId}
              onNotify={notify}
            />
          ) : workspaceTab === "training" ? (
            <TrainingPanel
              voices={voices}
              selectedVoiceId={selectedVoiceId}
              tenantId={tenantId}
              onSelectVoiceId={setSelectedVoiceId}
              onVoiceUpdated={(updated) => {
                setVoices((prev) =>
                  prev.map((v) =>
                    v.voice_id === updated.voice_id ? updated : v,
                  ),
                );
              }}
              onOpenABTest={(voiceId, checkpointId, engine) => {
                setSelectedVoiceId(voiceId);
                setRequestedCheckpoint({ voiceId, checkpointId, engine });
                setDrawerOpen(true);
              }}
              onNotify={notify}
            />
          ) : workspaceTab === "singing" ? (
            <SingingStudioTab
              voices={voices}
              selectedVoiceId={selectedVoiceId}
              tenantId={tenantId}
              onSelectVoiceId={setSelectedVoiceId}
              onNotify={notify}
            />
          ) : (
            <MeetingStudioTab tenantId={tenantId} onNotify={notify} />
          )}
        </main>

        {drawerOpen && selectedVoice && (
          <PlaygroundDrawer
            voice={selectedVoice}
            tenantId={tenantId}
            defaultProvider={health?.default_provider ?? "mock"}
            healthLoaded={Boolean(health)}
            providerReady={health?.provider_health.ready ?? false}
            providerDetail={health?.provider_health.detail ?? ""}
            availableEngines={health?.provider_health.available_engines ?? []}
            defaultEngine={
              health?.provider_health.default_engine ??
              health?.provider_health.engine ??
              ""
            }
            latestProgress={latestProgress}
            requestedCheckpoint={requestedCheckpoint}
            onClose={() => setDrawerOpen(false)}
            onVoiceUpdated={(updated) => {
              setVoices((prev) => prev.map((v) => (v.voice_id === updated.voice_id ? updated : v)));
            }}
            onNotify={notify}
          />
        )}
      </div>

      {createModalOpen && (
        <CreateVoiceModal
          name={newName}
          lang={newLang}
          speed={newSpeed}
          busy={creatingVoice}
          onChangeName={setNewName}
          onChangeLang={setNewLang}
          onChangeSpeed={setNewSpeed}
          onClose={() => setCreateModalOpen(false)}
          onSubmit={(e) => void handleCreateVoice(e)}
        />
      )}

      {sampleTarget && (
        <DirectSampleModal
          voice={sampleTarget}
          tenantId={tenantId}
          onClose={() => setSampleTarget(null)}
          onUploaded={(updated) => {
            setVoices((prev) => prev.map((v) => (v.voice_id === updated.voice_id ? updated : v)));
          }}
          onNotify={notify}
        />
      )}

      {inviteTarget && (
        <InviteModal
          voice={inviteTarget}
          invite={inviteResult}
          busy={inviteBusy}
          onClose={() => {
            setInviteTarget(null);
            setInviteResult(null);
          }}
          onCreateInvite={handleCreateInvite}
          onCopySuccess={(msg) => notify(msg)}
        />
      )}

      {toasts.length > 0 && (
        <div className="toast-stack" role="status" aria-live="polite">
          {toasts.map((t) => (
            <div
              key={t.id}
              className={`toast-item ${t.isError ? "toast-err" : "toast-ok"}`}
            >
              {t.message}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

"use client";

import React, { useCallback, useEffect, useState } from "react";
import { IconPlus } from "@/components/Icons";
import { InviteModal } from "@/components/InviteModal";
import { PlaygroundDrawer } from "@/components/PlaygroundDrawer";
import { StudioHeader } from "@/components/StudioHeader";
import { CreateVoiceModal, TokenModal } from "@/components/StudioModals";
import { VoiceTable } from "@/components/VoiceTable";
import {
  ApiError,
  archiveVoice,
  createVoice,
  createVoiceInvite,
  fetchHealth,
  listVoices,
  loadStoredTenant,
  loadStoredToken,
  publishVoice,
  saveStoredTenant,
  saveStoredToken,
} from "@/lib/api";
import { type SseConnectionState, subscribeJobEvents } from "@/lib/sse";
import type {
  HealthResponse,
  InviteCreateResponse,
  JobProgressEvent,
  LanguageTag,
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
  const [token, setToken] = useState("");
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
  const [drawerOpen, setDrawerOpen] = useState(false);

  const [tokenModalOpen, setTokenModalOpen] = useState(false);
  const [tokenDraft, setTokenDraft] = useState("");
  const [tenantDraft, setTenantDraft] = useState("default");

  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newLang, setNewLang] = useState<LanguageTag>("zh-TW-en-mix");
  const [newSpeed, setNewSpeed] = useState(1.0);
  const [creatingVoice, setCreatingVoice] = useState(false);

  const [inviteTarget, setInviteTarget] = useState<VoiceProfile | null>(null);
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
    async (activeToken: string, activeTenant: string, filter: VoiceStatus | "") => {
      if (!activeToken.trim()) {
        setVoices([]);
        return;
      }
      setLoadingVoices(true);
      try {
        const items = await listVoices(activeToken, activeTenant, filter);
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
    const storedToken = loadStoredToken();
    const storedTenant = loadStoredTenant();
    setToken(storedToken);
    setTenantId(storedTenant);
    setTokenDraft(storedToken);
    setTenantDraft(storedTenant);
    setHydrated(true);
    void loadHealth();
  }, [loadHealth]);

  useEffect(() => {
    if (!hydrated) return;
    void loadVoices(token, tenantId, statusFilter);
  }, [hydrated, token, tenantId, statusFilter, loadVoices]);

  useEffect(() => {
    if (!hydrated || !token.trim()) {
      setSseState("idle");
      return;
    }
    return subscribeJobEvents({
      token,
      tenantId,
      onStateChange: setSseState,
      onProgress: (ev) => {
        setLatestProgress(ev);
        if (ev.status === "ok" || ev.status === "failed") {
          void loadVoices(token, tenantId, statusFilter);
        }
      },
    });
  }, [hydrated, token, tenantId, statusFilter, loadVoices]);

  const selectedVoice =
    voices.find((v) => v.voice_id === selectedVoiceId) ?? null;

  const handleSaveToken = () => {
    saveStoredToken(tokenDraft);
    saveStoredTenant(tenantDraft);
    setToken(tokenDraft.trim());
    setTenantId(tenantDraft.trim() || "default");
    setTokenModalOpen(false);
    notify("連線設定已更新");
  };

  const handleCreateVoice = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) {
      notify("請輸入聲線名稱", true);
      return;
    }
    setCreatingVoice(true);
    try {
      const created = await createVoice(token, tenantId, {
        display_name: newName.trim(),
        language_tags: [newLang],
        default_speed: newSpeed,
      });
      setVoices((prev) => [created, ...prev]);
      setCreateModalOpen(false);
      setNewName("");
      notify(`已建立聲線 ${created.display_name}`);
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
      const res = await publishVoice(token, tenantId, voice.voice_id);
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

  const handleArchive = async (voice: VoiceProfile) => {
    try {
      const updated = await archiveVoice(token, tenantId, voice.voice_id);
      setVoices((prev) =>
        prev.map((v) => (v.voice_id === updated.voice_id ? updated : v)),
      );
      notify(`已封存 ${updated.display_name}`);
    } catch (err) {
      const msg =
        err instanceof ApiError ? `[${err.errorCode}] ${err.message}` : "封存失敗";
      notify(msg, true);
    }
  };

  const handleCreateInvite = async (ttlHours: number, promptScript: string[]) => {
    if (!inviteTarget) return;
    setInviteBusy(true);
    try {
      const res = await createVoiceInvite(
        token,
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
        hasToken={Boolean(token.trim())}
        drawerOpen={drawerOpen && Boolean(selectedVoice)}
        onToggleDrawer={() => {
          if (!selectedVoice && voices.length > 0) {
            setSelectedVoiceId(voices[0].voice_id);
            setDrawerOpen(true);
          } else {
            setDrawerOpen((prev) => !prev);
          }
        }}
        onOpenTokenModal={() => {
          setTokenDraft(token);
          setTenantDraft(tenantId);
          setTokenModalOpen(true);
        }}
        onRefresh={() => {
          void loadHealth();
          void loadVoices(token, tenantId, statusFilter);
        }}
      />

      {!token.trim() && hydrated && (
        <div
          style={{
            padding: "8px 12px",
            borderBottom: "1px solid var(--border)",
            background: "var(--surface-2)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            flexWrap: "wrap",
          }}
        >
          <span style={{ fontSize: 13 }}>
            尚未設定 Bearer API Token，請點擊設定以載入與管理租戶聲線。
          </span>
          <button
            type="button"
            className="action-btn action-btn-primary"
            onClick={() => setTokenModalOpen(true)}
          >
            設定 API Token
          </button>
        </div>
      )}

      <div className="workspace-main">
        <main className="registry-pane">
          <div className="toolbar-row">
            <div className="toolbar-group">
              <select
                className="select-ctrl"
                aria-label="篩選聲線狀態"
                value={statusFilter}
                onChange={(e) =>
                  setStatusFilter(e.target.value as VoiceStatus | "")
                }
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
            </div>

            <div className="toolbar-group">
              <button
                type="button"
                className="action-btn action-btn-primary"
                disabled={!token.trim()}
                onClick={() => setCreateModalOpen(true)}
              >
                <IconPlus size={14} />
                <span>新增聲線</span>
              </button>
            </div>
          </div>

          <VoiceTable
            voices={voices}
            selectedVoiceId={selectedVoiceId}
            loading={loadingVoices}
            onSelectVoice={(voice) => {
              setSelectedVoiceId(voice.voice_id);
              setDrawerOpen(true);
            }}
            onGenerateInvite={(voice) => {
              setInviteTarget(voice);
              setInviteResult(null);
            }}
            onPublishVoice={(voice) => void handlePublish(voice)}
            onArchiveVoice={(voice) => void handleArchive(voice)}
          />
        </main>

        {drawerOpen && selectedVoice && (
          <PlaygroundDrawer
            voice={selectedVoice}
            token={token}
            tenantId={tenantId}
            latestProgress={latestProgress}
            onClose={() => setDrawerOpen(false)}
            onVoiceUpdated={(updated) => {
              setVoices((prev) =>
                prev.map((v) =>
                  v.voice_id === updated.voice_id ? updated : v,
                ),
              );
            }}
            onNotify={notify}
          />
        )}
      </div>

      {tokenModalOpen && (
        <TokenModal
          tokenDraft={tokenDraft}
          tenantDraft={tenantDraft}
          onChangeToken={setTokenDraft}
          onChangeTenant={setTenantDraft}
          onClose={() => setTokenModalOpen(false)}
          onSave={handleSaveToken}
        />
      )}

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

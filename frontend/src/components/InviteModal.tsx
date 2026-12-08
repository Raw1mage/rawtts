"use client";

import React, { useState } from "react";
import { getBasePath } from "@/lib/api";
import type { InviteCreateResponse, VoiceProfile } from "@/lib/types";
import { IconClose, IconCopy } from "./Icons";

interface InviteModalProps {
  voice: VoiceProfile;
  invite: InviteCreateResponse | null;
  busy: boolean;
  onClose: () => void;
  onCreateInvite: (ttlHours: number, promptScript: string[]) => Promise<void>;
  onCopySuccess: (msg: string) => void;
}

const DEFAULT_SCRIPT = [
  "歡迎收聽本次簡報，今天我們將介紹台灣本地化語音合成系統。",
  "支援繁體中文與 English 混合發音，並可即時調整專有名詞讀法。",
];

export function InviteModal({
  voice,
  invite,
  busy,
  onClose,
  onCreateInvite,
  onCopySuccess,
}: InviteModalProps) {
  const [ttlHours, setTtlHours] = useState(24);
  const [scriptText, setScriptText] = useState(DEFAULT_SCRIPT.join("\n"));

  const inviteUrl =
    invite && typeof window !== "undefined"
      ? `${window.location.origin}${getBasePath()}/invite/${invite.invite_token}`
      : "";

  const handleCopy = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      onCopySuccess(`已複製${label}`);
    } catch {
      onCopySuccess("無法自動複製，請手動選取");
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <span>錄音邀請連結 — {voice.display_name}</span>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="關閉"
            title="關閉"
          >
            <IconClose />
          </button>
        </div>

        <div className="modal-body">
          {!invite ? (
            <>
              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  有效時數 (1–168 小時)
                </span>
                <input
                  type="number"
                  min={1}
                  max={168}
                  value={ttlHours}
                  onChange={(e) => setTtlHours(Number(e.target.value) || 24)}
                  className="input-ctrl"
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  提詞機腳本 (每行一句)
                </span>
                <textarea
                  rows={4}
                  value={scriptText}
                  onChange={(e) => setScriptText(e.target.value)}
                  className="textarea-ctrl"
                />
              </label>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button type="button" className="action-btn" onClick={onClose}>
                  取消
                </button>
                <button
                  type="button"
                  className="action-btn action-btn-primary"
                  disabled={busy}
                  onClick={() => {
                    const lines = scriptText
                      .split(/\r?\n/)
                      .map((l) => l.trim())
                      .filter(Boolean);
                    void onCreateInvite(ttlHours, lines.length ? lines : DEFAULT_SCRIPT);
                  }}
                >
                  {busy ? "產生中..." : "產生免登入邀請連結"}
                </button>
              </div>
            </>
          ) : (
            <>
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                請將此免登入連結傳送給講者，講者需先唸出授權聲明與驗證碼再錄製樣本：
              </div>

              <div style={{ display: "flex", gap: 6 }}>
                <input
                  type="text"
                  readOnly
                  value={inviteUrl}
                  className="input-ctrl"
                  style={{ flex: "1 1 auto", fontFamily: "var(--font-mono)", fontSize: 12 }}
                />
                <button
                  type="button"
                  className="icon-btn"
                  onClick={() => void handleCopy(inviteUrl, "邀請連結")}
                  aria-label="複製邀請連結"
                  title="複製邀請連結"
                >
                  <IconCopy />
                </button>
              </div>

              <div
                style={{
                  border: "1px solid var(--border)",
                  background: "var(--bg)",
                  padding: 10,
                  fontSize: 13,
                }}
              >
                <div>
                  <strong>授權驗證碼：</strong>
                  <span style={{ fontFamily: "var(--font-mono)" }}>
                    {invite.consent_code}
                  </span>
                </div>
                <div style={{ marginTop: 4 }}>
                  <strong>授權聲明：</strong>
                  {invite.consent_phrase}
                </div>
                <div style={{ marginTop: 4, fontSize: 12, color: "var(--text-muted)" }}>
                  到期時間：{new Date(invite.expires_at).toLocaleString()}
                </div>
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="action-btn action-btn-primary"
                  onClick={onClose}
                >
                  完成
                </button>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

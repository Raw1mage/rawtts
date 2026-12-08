"use client";

import React from "react";
import type { LanguageTag } from "@/lib/types";
import { IconClose } from "./Icons";

interface CreateVoiceModalProps {
  name: string;
  lang: LanguageTag;
  speed: number;
  busy: boolean;
  onChangeName: (value: string) => void;
  onChangeLang: (value: LanguageTag) => void;
  onChangeSpeed: (value: number) => void;
  onClose: () => void;
  onSubmit: (e: React.FormEvent) => void;
}

export function CreateVoiceModal({
  name,
  lang,
  speed,
  busy,
  onChangeName,
  onChangeLang,
  onChangeSpeed,
  onClose,
  onSubmit,
}: CreateVoiceModalProps) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <span>建立新聲線</span>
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
        <form className="modal-body" onSubmit={onSubmit}>
          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              聲線顯示名稱
            </span>
            <input
              type="text"
              className="input-ctrl"
              placeholder="例如：林講師 (台灣國語)"
              value={name}
              onChange={(e) => onChangeName(e.target.value)}
              required
            />
          </label>

          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              語系設定
            </span>
            <select
              className="select-ctrl"
              value={lang}
              onChange={(e) => onChangeLang(e.target.value as LanguageTag)}
            >
              <option value="zh-TW-en-mix">
                zh-TW-en-mix (台灣國語 + 英文混讀)
              </option>
              <option value="zh-TW">zh-TW (台灣國語)</option>
              <option value="en-US">en-US (美式英語)</option>
            </select>
          </label>

          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              預設語速 ({speed.toFixed(2)}x)
            </span>
            <input
              type="range"
              min={0.5}
              max={2.0}
              step={0.05}
              value={speed}
              onChange={(e) => onChangeSpeed(Number(e.target.value))}
            />
          </label>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="action-btn" onClick={onClose}>
              取消
            </button>
            <button
              type="submit"
              className="action-btn action-btn-primary"
              disabled={busy}
            >
              {busy ? "建立中..." : "建立聲線"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

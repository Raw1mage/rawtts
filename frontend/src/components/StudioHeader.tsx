"use client";

import React from "react";
import type { SseConnectionState } from "@/lib/sse";
import type { HealthResponse } from "@/lib/types";
import { IconRefresh, IconSliders } from "./Icons";

interface StudioHeaderProps {
  health: HealthResponse | null;
  healthError: string | null;
  sseState: SseConnectionState;
  drawerOpen: boolean;
  onToggleDrawer: () => void;
  onRefresh: () => void;
}

export function StudioHeader({
  health,
  healthError,
  sseState,
  drawerOpen,
  onToggleDrawer,
  onRefresh,
}: StudioHeaderProps) {
  const healthLampClass = healthError
    ? "lamp-err"
    : health?.provider_health.ready
      ? "lamp-ok"
      : health
        ? "lamp-warn"
        : "lamp-idle";

  const healthLabel = healthError
    ? "API 離線"
    : health
      ? `${health.default_provider} (${health.provider_health.ready ? "ready" : "standby"})`
      : "檢查中";

  const sseLampClass =
    sseState === "connected"
      ? "lamp-ok"
      : sseState === "error"
        ? "lamp-err"
        : sseState === "connecting"
          ? "lamp-warn"
          : "lamp-idle";

  return (
    <header className="studio-header">
      <div className="header-left">
        <span className="brand-title">RawTTS Studio</span>
        <span
          className="status-pill"
          title={healthError ?? health?.provider_health.detail ?? "Health"}
        >
          <span className={`lamp ${healthLampClass}`} />
          <span>{healthLabel}</span>
        </span>
        <span
          className="status-pill col-hide-mobile"
          title={`SSE: ${sseState}`}
        >
          <span className={`lamp ${sseLampClass}`} />
          <span>SSE: {sseState}</span>
        </span>
      </div>

      <div className="header-right">
        <button
          type="button"
          className="icon-btn"
          onClick={onRefresh}
          aria-label="重新整理語音列表"
          title="重新整理語音列表"
        >
          <IconRefresh />
        </button>
        <button
          type="button"
          className="icon-btn"
          onClick={onToggleDrawer}
          aria-label={drawerOpen ? "關閉測試面板" : "開啟測試面板"}
          title={drawerOpen ? "關閉測試面板" : "開啟測試面板"}
        >
          <IconSliders />
        </button>
      </div>
    </header>
  );
}

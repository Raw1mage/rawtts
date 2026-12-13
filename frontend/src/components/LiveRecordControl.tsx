"use client";

import React from "react";
import type { LiveAudioTelemetry } from "@/lib/wav-recorder";

const BAR_COUNT = 40;
const SVG_WIDTH = 240;
const SVG_HEIGHT = 40;

interface LiveRecordControlProps {
  recording: boolean;
  disabled?: boolean;
  telemetry: LiveAudioTelemetry | null;
  idleLabel?: string;
  idleHint?: string;
  onStart: () => void;
  onStop: () => void;
  children?: React.ReactNode;
}

function formatTimer(durationSec: number): string {
  const totalSec = Math.max(0, Math.floor(durationSec));
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function LiveRecordControl({
  recording,
  disabled = false,
  telemetry,
  idleLabel = "開始錄音",
  idleHint = "建議前後保留約 1 秒安靜停頓、距離麥克風 15–20 cm",
  onStart,
  onStop,
  children,
}: LiveRecordControlProps) {
  const waveform = telemetry?.waveform ?? [];
  const clipping = Boolean(recording && telemetry?.clipping);
  const barStep = SVG_WIDTH / BAR_COUNT;
  const barWidth = Math.max(2, barStep - 2);

  return (
    <div className="live-record-panel">
      <div className="live-record-top">
        <div className="live-record-actions">
          <button
            type="button"
            className={`record-toggle-btn ${recording ? "is-recording" : ""}`}
            disabled={disabled && !recording}
            aria-pressed={recording}
            aria-label={recording ? "停止錄音" : idleLabel}
            onClick={recording ? onStop : onStart}
          >
            {recording ? (
              <>
                <span className="record-stop-square" aria-hidden="true" />
                <span>停止錄音</span>
                <span className="record-timer">
                  {formatTimer(telemetry?.durationSec ?? 0)}
                </span>
              </>
            ) : (
              <>
                <span className="record-dot" aria-hidden="true" />
                <span>{idleLabel}</span>
              </>
            )}
          </button>
          {children}
        </div>

        <span
          className="cell-subline"
          style={{
            color: clipping ? "var(--err)" : undefined,
            fontWeight: clipping ? 600 : undefined,
          }}
        >
          {recording && telemetry
            ? `Peak ${telemetry.peakDbfs.toFixed(1)} dBFS · SNR ${telemetry.snrDb.toFixed(1)} dB${clipping ? " (過大爆音!)" : ""}`
            : idleHint}
        </span>
      </div>

      <div className="waveform-strip" aria-hidden="true">
        <svg
          className="waveform-svg"
          viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
          preserveAspectRatio="none"
        >
          {Array.from({ length: BAR_COUNT }, (_, idx) => {
            const amp = recording ? Math.max(0, Math.min(1, waveform[idx] ?? 0)) : 0;
            const barHeight = recording ? Math.max(3, Math.round(amp * 34 + 3)) : 3;
            const x = idx * barStep + 1;
            const y = (SVG_HEIGHT - barHeight) / 2;
            const fill = !recording
              ? "var(--border-strong, var(--border))"
              : clipping
                ? "var(--err)"
                : amp > 0.08
                  ? "var(--ok)"
                  : "var(--accent)";
            return (
              <rect
                key={idx}
                x={x}
                y={y}
                width={barWidth}
                height={barHeight}
                rx={1}
                fill={fill}
                opacity={recording ? (amp > 0.04 ? 0.95 : 0.45) : 0.55}
              />
            );
          })}
        </svg>
      </div>
    </div>
  );
}

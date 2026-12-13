"use client";

import React, { useEffect, useRef } from "react";
import type { VoiceProfile, VoiceStatus } from "@/lib/types";
import { IconDots } from "./Icons";

interface VoiceTableProps {
  voices: VoiceProfile[];
  selectedVoiceId: string | null;
  loading: boolean;
  onSelectVoice: (voice: VoiceProfile) => void;
  onOpenSample: (voice: VoiceProfile) => void;
  onOpenCorpus: (voice: VoiceProfile) => void;
  onOpenTraining: (voice: VoiceProfile) => void;
  onOpenSinging: (voice: VoiceProfile) => void;
  onPublishVoice: (voice: VoiceProfile) => void;
  onDeleteVoice: (voice: VoiceProfile) => void;
}

function statusBadgeClass(status: VoiceStatus): string {
  if (status === "PUBLISHED") return "badge badge-published";
  if (status === "PREVIEW_READY") return "badge badge-preview";
  if (status === "ARCHIVED") return "badge badge-archived";
  return "badge";
}

export function VoiceTable({
  voices,
  selectedVoiceId,
  loading,
  onSelectVoice,
  onOpenSample,
  onOpenCorpus,
  onOpenTraining,
  onOpenSinging,
  onPublishVoice,
  onDeleteVoice,
}: VoiceTableProps) {
  const tableRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const closeAllMenus = (except?: Element | null) => {
      const root = tableRef.current;
      if (!root) return;
      root.querySelectorAll("details.overflow-details[open]").forEach((el) => {
        if (el !== except) el.removeAttribute("open");
      });
    };

    const handleDocClick = (e: MouseEvent) => {
      const target = e.target as Element | null;
      const details = target?.closest("details.overflow-details") ?? null;
      closeAllMenus(details);
    };

    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeAllMenus(null);
    };

    document.addEventListener("click", handleDocClick);
    document.addEventListener("keydown", handleEsc);
    return () => {
      document.removeEventListener("click", handleDocClick);
      document.removeEventListener("keydown", handleEsc);
    };
  }, []);

  const closeMenuFromChild = (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    const details = e.currentTarget.closest("details.overflow-details");
    details?.removeAttribute("open");
  };

  return (
    <div className="table-wrap" ref={tableRef}>
      <table className="voice-grid">
        <thead>
          <tr>
            <th>聲線名稱</th>
            <th className="col-hide-mobile">狀態</th>
            <th className="col-hide-mobile">語系</th>
            <th className="col-hide-mobile">預設語速</th>
            <th className="col-hide-mobile">音訊指標</th>
            <th style={{ width: 52, textAlign: "center" }}>操作</th>
          </tr>
        </thead>
        <tbody>
          {voices.length === 0 ? (
            <tr>
              <td
                colSpan={6}
                style={{
                  height: 84,
                  textAlign: "center",
                  color: "var(--text-muted)",
                }}
              >
                {loading
                  ? "載入聲線列表中..."
                  : "尚無聲線資料（請點擊「新增聲線」建立）"}
              </td>
            </tr>
          ) : (
            voices.map((v) => {
              const selected = v.voice_id === selectedVoiceId;
              const metricsText = v.audio_metrics
                ? `${v.audio_metrics.duration_sec.toFixed(1)}s · SNR ${v.audio_metrics.snr_db.toFixed(1)}dB`
                : "尚未錄音";

              return (
                <tr
                  key={v.voice_id}
                  className={selected ? "row-selected" : undefined}
                  onClick={() => onSelectVoice(v)}
                >
                  <td>
                    <div className="cell-title-wrap">
                      <span className="cell-title">{v.display_name}</span>
                      <span className="cell-subline">{v.voice_id}</span>
                      <span className="cell-subline mobile-subline">
                        {v.status} · {v.language_tags.join(", ")} ·{" "}
                        {v.default_speed.toFixed(1)}x
                      </span>
                    </div>
                  </td>
                  <td className="col-hide-mobile nowrap-cell">
                    <span className={statusBadgeClass(v.status)}>
                      {v.status}
                    </span>
                    {v.release_version > 0 && (
                      <span
                        className="cell-subline"
                        style={{ marginLeft: 6 }}
                      >
                        v{v.release_version}
                      </span>
                    )}
                  </td>
                  <td className="col-hide-mobile nowrap-cell">
                    {v.language_tags.join(", ")}
                  </td>
                  <td className="col-hide-mobile nowrap-cell">
                    {v.default_speed.toFixed(2)}x
                  </td>
                  <td className="col-hide-mobile nowrap-cell">
                    <span className="cell-subline">{metricsText}</span>
                  </td>
                  <td
                    className="nowrap-cell"
                    style={{ textAlign: "center" }}
                    onClick={(e) => e.stopPropagation()}
                  >
                    <div
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 6,
                      }}
                    >
                      <button
                        type="button"
                        className="btn"
                        disabled={v.status === "ARCHIVED"}
                        onClick={() => onOpenSample(v)}
                      >
                        錄音 / 上傳
                      </button>
                      <details className="overflow-details">
                      <summary
                        className="overflow-summary"
                        aria-label={`更多操作: ${v.display_name}`}
                        title="更多操作"
                      >
                        <IconDots />
                      </summary>
                      <div className="overflow-menu">
                        <button
                          type="button"
                          className="overflow-item"
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onSelectVoice(v);
                          }}
                        >
                          開啟測試面板
                        </button>
                        <button
                          type="button"
                          className="overflow-item"
                          disabled={v.status === "ARCHIVED"}
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onOpenSample(v);
                          }}
                        >
                          錄音 / 上傳音檔
                        </button>
                        <button
                          type="button"
                          className="overflow-item"
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onOpenCorpus(v);
                          }}
                        >
                          語料審閱工作台
                        </button>
                        <button
                          type="button"
                          className="overflow-item"
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onOpenTraining(v);
                          }}
                        >
                          模型訓練與權重
                        </button>
                        <button
                          type="button"
                          className="overflow-item"
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onOpenSinging(v);
                          }}
                        >
                          AI 翻唱
                        </button>
                        <button
                          type="button"
                          className="overflow-item"
                          disabled={v.status !== "PREVIEW_READY"}
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onPublishVoice(v);
                          }}
                        >
                          發布聲線 (Publish)
                        </button>
                        <button
                          type="button"
                          className="overflow-item"
                          style={{ color: "var(--danger, #f87171)" }}
                          onClick={(e) => {
                            closeMenuFromChild(e);
                            onDeleteVoice(v);
                          }}
                        >
                          刪除聲線
                        </button>
                      </div>
                    </details>
                    </div>
                  </td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>
    </div>
  );
}

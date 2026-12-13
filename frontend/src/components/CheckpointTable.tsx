"use client";

import React from "react";
import type { TrainingEngine, VoiceCheckpoint } from "@/lib/types";

interface CheckpointTableProps {
  checkpoints: VoiceCheckpoint[];
  activeCheckpointId: string | null;
  checkpointsError: string | null;
  ckptBusyId: string | null;
  onActivate: (ckpt: VoiceCheckpoint) => void;
  onOpenABTest: (checkpointId: string, engine: TrainingEngine) => void;
  onDelete: (ckpt: VoiceCheckpoint) => void;
}

export function CheckpointTable({
  checkpoints,
  activeCheckpointId,
  checkpointsError,
  ckptBusyId,
  onActivate,
  onOpenABTest,
  onDelete,
}: CheckpointTableProps) {
  return (
    <section
      className="corpus-section"
      aria-label="Checkpoint 權重版本清單"
      style={{ borderBottom: "none" }}
    >
      <div className="corpus-section-head">
        <span className="corpus-section-title">Checkpoint 版本清單</span>
        <span className="cell-subline">共 {checkpoints.length} 個權重版本</span>
      </div>

      <div className="table-wrap" style={{ border: "1px solid var(--border)" }}>
        <table className="voice-grid">
          <thead>
            <tr>
              <th>Checkpoint ID</th>
              <th className="col-hide-mobile">Engine</th>
              <th className="col-hide-mobile">Snapshot</th>
              <th className="col-hide-mobile">Loss / VRAM</th>
              <th className="col-hide-mobile">SHA-256</th>
              <th>狀態</th>
              <th className="nowrap-cell">操作</th>
            </tr>
          </thead>
          <tbody>
            {checkpointsError ? (
              <tr>
                <td
                  colSpan={7}
                  style={{ textAlign: "center", color: "var(--err)", padding: 16 }}
                >
                  {checkpointsError}
                </td>
              </tr>
            ) : checkpoints.length === 0 ? (
              <tr>
                <td
                  colSpan={7}
                  style={{
                    textAlign: "center",
                    color: "var(--text-muted)",
                    padding: 16,
                  }}
                >
                  尚無 LoRA Checkpoint 版本
                </td>
              </tr>
            ) : (
              checkpoints.map((ckpt) => {
                const isActive =
                  ckpt.is_active || ckpt.checkpoint_id === activeCheckpointId;
                const busy = ckptBusyId === ckpt.checkpoint_id;
                const lossStr =
                  ckpt.metrics?.final_loss != null
                    ? ckpt.metrics.final_loss.toFixed(4)
                    : "—";
                const vramStr =
                  ckpt.metrics?.vram_peak_mb != null
                    ? `${ckpt.metrics.vram_peak_mb} MiB`
                    : "—";

                return (
                  <tr key={ckpt.checkpoint_id}>
                    <td>
                      <div className="cell-title-wrap">
                        <span style={{ fontWeight: 600, fontSize: 12 }}>
                          {ckpt.checkpoint_id}
                        </span>
                        <span className="cell-subline mobile-subline">
                          {ckpt.engine} · loss {lossStr} · {vramStr}
                        </span>
                      </div>
                    </td>
                    <td className="col-hide-mobile nowrap-cell">{ckpt.engine}</td>
                    <td className="col-hide-mobile nowrap-cell">{ckpt.snapshot_id}</td>
                    <td className="col-hide-mobile nowrap-cell">
                      {lossStr} / {vramStr}
                    </td>
                    <td className="col-hide-mobile nowrap-cell">
                      {ckpt.artifact_sha256.slice(0, 12)}…
                    </td>
                    <td className="nowrap-cell">
                      <span className={isActive ? "badge badge-published" : "badge"}>
                        {isActive ? "已啟用" : "待命"}
                      </span>
                    </td>
                    <td className="nowrap-cell">
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="action-btn"
                          disabled={busy || isActive}
                          onClick={() => onActivate(ckpt)}
                        >
                          啟用
                        </button>
                        <button
                          type="button"
                          className="action-btn action-btn-primary"
                          onClick={() =>
                            onOpenABTest(ckpt.checkpoint_id, ckpt.engine)
                          }
                        >
                          A/B 試聽
                        </button>
                        <button
                          type="button"
                          className="action-btn action-btn-danger"
                          disabled={busy}
                          onClick={() => onDelete(ckpt)}
                        >
                          刪除
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}

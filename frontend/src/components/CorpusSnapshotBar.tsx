"use client";

import React from "react";
import { resolveBlobUrl } from "@/lib/api";
import type { CorpusSnapshot } from "@/lib/types";

interface CorpusSnapshotBarProps {
  approvedCount: number;
  approvedDurationSec: number;
  includePromptBank: boolean;
  freezing: boolean;
  loadingSnapshots: boolean;
  snapshotsError: string | null;
  snapshots: CorpusSnapshot[];
  signedUrlsBySnap: Record<string, Record<string, string | null | undefined>>;
  onChangeIncludePromptBank: (checked: boolean) => void;
  onFreeze: () => void;
}

const MIN_HARD_SEC = 60;
const RECOMMENDED_SEC = 300;

function formatSignedLinkLabel(key: string): string {
  if (key === "voxcpm_train_jsonl") return "voxcpm_train.jsonl";
  if (key === "voxcpm_val_jsonl") return "voxcpm_val.jsonl";
  if (key === "cosyvoice_kaldi" || key.startsWith("cosyvoice_kaldi_")) {
    return key.replace("cosyvoice_kaldi_", "kaldi/");
  }
  if (key === "gptsovits_list") return "gptsovits.list";
  if (key === "manifest" || key === "manifest_json") return "manifest.json";
  return key;
}

export function CorpusSnapshotBar({
  approvedCount,
  approvedDurationSec,
  includePromptBank,
  freezing,
  loadingSnapshots,
  snapshotsError,
  snapshots,
  signedUrlsBySnap,
  onChangeIncludePromptBank,
  onFreeze,
}: CorpusSnapshotBarProps) {
  const meetsHardFloor = approvedDurationSec >= MIN_HARD_SEC && approvedCount > 0;
  const meetsRecommended = approvedDurationSec >= RECOMMENDED_SEC;

  return (
    <section className="corpus-section" aria-label="凍結訓練語料與快照清單">
      <div className="corpus-section-head">
        <div>
          <span className="corpus-section-title">凍結訓練語料</span>
          <span
            className="cell-subline"
            style={{ marginLeft: 10 }}
          >
            已核准 {approvedCount} 筆 · 共 {approvedDurationSec.toFixed(1)} 秒{" "}
            {meetsRecommended
              ? "（已達 5 分鐘建議門檻）"
              : meetsHardFloor
                ? "（已達 60 秒最低門檻，建議累積至 5 分鐘）"
                : "（未達 60 秒最低門檻）"}
          </span>
        </div>

        <div className="corpus-upload-row">
          <label
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12,
              cursor: "pointer",
            }}
          >
            <input
              type="checkbox"
              checked={includePromptBank}
              onChange={(e) => onChangeIncludePromptBank(e.target.checked)}
            />
            <span>包含引導錄音</span>
          </label>
          <button
            type="button"
            className="action-btn action-btn-primary"
            disabled={freezing || !meetsHardFloor}
            onClick={onFreeze}
          >
            {freezing ? "凍結中..." : "凍結訓練語料"}
          </button>
        </div>
      </div>

      {snapshotsError ? (
        <div style={{ fontSize: 12, color: "var(--err)" }}>
          載入快照失敗：{snapshotsError}
        </div>
      ) : loadingSnapshots && snapshots.length === 0 ? (
        <div className="cell-subline">載入歷史快照中...</div>
      ) : snapshots.length === 0 ? (
        <div className="cell-subline">
          尚未建立不可變語料快照（核准至少 60 秒語料後可凍結為 rawtts-corpus-v1）。
        </div>
      ) : (
        <div className="corpus-snapshot-list">
          {snapshots.map((snap) => {
            const urls = signedUrlsBySnap[snap.snapshot_id] ?? snap.signed_urls ?? {};
            const urlEntries = Object.entries(urls).filter(
              (entry): entry is [string, string] => Boolean(entry[1]),
            );

            return (
              <div key={snap.snapshot_id} className="corpus-snapshot-row">
                <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                  <span style={{ fontWeight: 600 }}>
                    {snap.snapshot_id} · {snap.schema_version}
                  </span>
                  <span className="cell-subline">
                    {snap.clip_count} 筆 · {snap.total_duration_sec.toFixed(1)}s ·
                    SHA256 {snap.manifest_sha256.slice(0, 12)}…
                  </span>
                </div>

                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  {urlEntries.length > 0 ? (
                    urlEntries.map(([key, rawUrl]) => (
                      <a
                        key={key}
                        href={resolveBlobUrl(rawUrl)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="action-btn"
                        style={{
                          height: 28,
                          fontSize: 11,
                          padding: "0 8px",
                          textDecoration: "none",
                        }}
                      >
                        {formatSignedLinkLabel(key)}
                      </a>
                    ))
                  ) : (
                    <>
                      <span className="badge">voxcpm_jsonl</span>
                      <span className="badge">cosyvoice_kaldi</span>
                      <span className="badge">gptsovits_list</span>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

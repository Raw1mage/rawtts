"use client";

import React, { useState } from "react";
import { resolveBlobUrl } from "@/lib/api";
import type { SingingJobRecord } from "@/lib/types";

type StemKind = "mix" | "vocals" | "instrumental" | "base_song";

interface SingingJobsTableProps {
  jobs: SingingJobRecord[];
  loadingJobs: boolean;
  jobsError: string | null;
  statusBadgeClass: (status: string) => string;
  statusLabel: (status: string, stage: string | null) => string;
}

export function SingingJobsTable({
  jobs,
  loadingJobs,
  jobsError,
  statusBadgeClass,
  statusLabel,
}: SingingJobsTableProps) {
  const [stemByJob, setStemByJob] = useState<Record<string, StemKind>>({});
  const [audioErrors, setAudioErrors] = useState<Record<string, string>>({});

  return (
    <section
      className="corpus-section"
      aria-label="翻唱紀錄與分軌 A/B 播放器"
      style={{ borderBottom: "none" }}
    >
      <div className="corpus-section-head">
        <span className="corpus-section-title">翻唱紀錄與分軌 A/B 播放器</span>
        <span className="cell-subline">共 {jobs.length} 筆任務</span>
      </div>

      <div className="table-wrap" style={{ border: "1px solid var(--border)" }}>
        <table className="voice-grid">
          <thead>
            <tr>
              <th>任務 / 分軌試聽</th>
              <th className="col-hide-mobile">狀態</th>
              <th className="col-hide-mobile">音高 / 音訊參數</th>
              <th className="col-hide-mobile">SHA-256</th>
              <th className="nowrap-cell">下載</th>
            </tr>
          </thead>
          <tbody>
            {jobsError ? (
              <tr>
                <td
                  colSpan={5}
                  style={{ textAlign: "center", color: "var(--err)", padding: 16 }}
                >
                  {jobsError}
                </td>
              </tr>
            ) : loadingJobs && jobs.length === 0 ? (
              <tr>
                <td
                  colSpan={5}
                  style={{
                    textAlign: "center",
                    color: "var(--text-muted)",
                    padding: 16,
                  }}
                >
                  載入 AI 翻唱紀錄中...
                </td>
              </tr>
            ) : jobs.length === 0 ? (
              <tr>
                <td
                  colSpan={5}
                  style={{
                    textAlign: "center",
                    color: "var(--text-muted)",
                    padding: 16,
                  }}
                >
                  尚無 AI 翻唱紀錄
                </td>
              </tr>
            ) : (
              jobs.map((job) => {
                const defaultStem: StemKind = job.mix_url
                  ? "mix"
                  : job.base_song_url
                    ? "base_song"
                    : "mix";
                const activeStem: StemKind =
                  stemByJob[job.singing_job_id] ?? defaultStem;
                const stemUrl =
                  activeStem === "mix"
                    ? job.mix_url
                    : activeStem === "vocals"
                      ? job.vocals_url
                      : activeStem === "instrumental"
                        ? job.instrumental_url
                        : job.base_song_url;
                const resolvedSrc = resolveBlobUrl(stemUrl);
                const errKey = `${job.singing_job_id}:${activeStem}`;
                const pitchText =
                  job.pitch_shift_applied != null
                    ? `${job.pitch_shift_applied >= 0 ? "+" : ""}${job.pitch_shift_applied} st`
                    : "—";
                const durText =
                  job.duration_sec != null ? `${job.duration_sec.toFixed(1)}s` : "—";
                const srText =
                  job.sample_rate != null ? `${job.sample_rate}Hz` : "—";

                return (
                  <tr key={job.singing_job_id}>
                    <td style={{ minWidth: 230 }}>
                      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        <span style={{ fontWeight: 600, fontSize: 12 }}>
                          {job.singing_job_id} ({job.mode} · {job.provider})
                        </span>
                        <div className="corpus-filter-tabs" role="group" aria-label="分軌切換">
                          {(
                            [
                              { k: "mix", label: "完整混音 mix", url: job.mix_url },
                              { k: "vocals", label: "翻唱人聲 vocals", url: job.vocals_url },
                              {
                                k: "instrumental",
                                label: "原曲伴奏 instrumental",
                                url: job.instrumental_url,
                              },
                              {
                                k: "base_song",
                                label: "原曲生成 base_song",
                                url: job.base_song_url,
                              },
                            ] as const
                          ).map((item) => (
                            <button
                              key={item.k}
                              type="button"
                              className={`corpus-filter-tab ${activeStem === item.k ? "is-active" : ""}`}
                              disabled={!item.url}
                              onClick={() =>
                                setStemByJob((prev) => ({
                                  ...prev,
                                  [job.singing_job_id]: item.k,
                                }))
                              }
                            >
                              {item.label}
                            </button>
                          ))}
                        </div>
                        {resolvedSrc ? (
                          <audio
                            key={resolvedSrc}
                            className="corpus-audio"
                            controls
                            preload="none"
                            src={resolvedSrc}
                            onError={() =>
                              setAudioErrors((prev) => ({
                                ...prev,
                                [errKey]: "音訊載入失敗（請檢查分軌檔案）",
                              }))
                            }
                          />
                        ) : (
                          <span className="cell-subline">尚未產出可播放分軌</span>
                        )}
                        {audioErrors[errKey] && (
                          <span style={{ fontSize: 11, color: "var(--err)" }}>
                            {audioErrors[errKey]}
                          </span>
                        )}
                        <span className="cell-subline mobile-subline">
                          {statusLabel(job.status, job.stage)} · {pitchText} · {durText}
                        </span>
                      </div>
                    </td>
                    <td className="col-hide-mobile nowrap-cell">
                      <span className={statusBadgeClass(job.status)}>
                        {statusLabel(job.status, job.stage)}
                      </span>
                    </td>
                    <td className="col-hide-mobile nowrap-cell">
                      {pitchText} · {durText} · {srText}
                    </td>
                    <td className="col-hide-mobile nowrap-cell">
                      {job.sha256 ? `${job.sha256.slice(0, 12)}…` : "—"}
                    </td>
                    <td className="nowrap-cell">
                      {resolvedSrc ? (
                        <a
                          href={resolvedSrc}
                          download={`${job.singing_job_id}_${activeStem}.wav`}
                          className="action-btn"
                          style={{ textDecoration: "none" }}
                        >
                          下載 {activeStem}
                        </a>
                      ) : (
                        <span className="cell-subline">—</span>
                      )}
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

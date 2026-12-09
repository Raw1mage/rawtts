"use client";

import React from "react";
import { resolveBlobUrl } from "@/lib/api";
import type { JobProgressEvent, SynthesisDeckResponse } from "@/lib/types";
import { IconClose, IconPlus } from "./Icons";

export interface SlideRow {
  slide_id: string;
  text: string;
}

interface PlaygroundDeckTabProps {
  slides: SlideRow[];
  deckBusy: boolean;
  canSynth: boolean;
  activeProgress: JobProgressEvent | null;
  deckResult: SynthesisDeckResponse | null;
  onChangeSlides: React.Dispatch<React.SetStateAction<SlideRow[]>>;
  onSynthesizeDeck: () => Promise<void>;
}

export function PlaygroundDeckTab({
  slides,
  deckBusy,
  canSynth,
  activeProgress,
  deckResult,
  onChangeSlides,
  onSynthesizeDeck,
}: PlaygroundDeckTabProps) {
  return (
    <>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
        }}
      >
        <span style={{ fontSize: 12, fontWeight: 600 }}>
          投影片腳本 ({slides.length} 頁)
        </span>
        <button
          type="button"
          className="icon-btn"
          style={{ width: 30, height: 30 }}
          aria-label="新增投影片"
          title="新增投影片"
          onClick={() =>
            onChangeSlides((prev) => [
              ...prev,
              {
                slide_id: `P${String(prev.length + 1).padStart(2, "0")}`,
                text: "",
              },
            ])
          }
        >
          <IconPlus size={14} />
        </button>
      </div>

      {slides.map((s, idx) => (
        <div
          key={idx}
          style={{
            border: "1px solid var(--border)",
            padding: 8,
            display: "flex",
            flexDirection: "column",
            gap: 6,
          }}
        >
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input
              type="text"
              className="input-ctrl"
              style={{ width: 84, fontFamily: "var(--font-mono)" }}
              value={s.slide_id}
              onChange={(e) =>
                onChangeSlides((prev) =>
                  prev.map((r, i) =>
                    i === idx ? { ...r, slide_id: e.target.value } : r,
                  ),
                )
              }
            />
            <span style={{ flex: 1 }} />
            <button
              type="button"
              className="icon-btn"
              style={{ width: 30, height: 30 }}
              disabled={slides.length <= 1}
              aria-label="移除投影片"
              title="移除投影片"
              onClick={() =>
                onChangeSlides((prev) => prev.filter((_, i) => i !== idx))
              }
            >
              <IconClose size={14} />
            </button>
          </div>
          <textarea
            rows={2}
            className="textarea-ctrl"
            placeholder="輸入此頁旁白..."
            value={s.text}
            onChange={(e) =>
              onChangeSlides((prev) =>
                prev.map((r, i) =>
                  i === idx ? { ...r, text: e.target.value } : r,
                ),
              )
            }
          />
        </div>
      ))}

      <button
        type="button"
        className="action-btn action-btn-primary"
        disabled={deckBusy || !canSynth}
        onClick={() => void onSynthesizeDeck()}
      >
        {deckBusy ? "批次合成中..." : "執行簡報批次合成"}
      </button>
      {!canSynth && (
        <div style={{ fontSize: 12, color: "var(--warn)" }}>
          僅 PUBLISHED 狀態聲線可執行簡報批次合成。
        </div>
      )}

      {activeProgress && (
        <div className="panel-box">
          <div style={{ fontSize: 12, fontWeight: 600 }}>
            即時進度 (SSE): {activeProgress.completed_items}/
            {activeProgress.total_items} · {activeProgress.status}
          </div>
          <div className="meter-bar-track">
            <div
              className="meter-bar-fill"
              style={{
                width: `${
                  activeProgress.total_items > 0
                    ? Math.round(
                        (activeProgress.completed_items /
                          activeProgress.total_items) *
                          100,
                      )
                    : 0
                }%`,
                background: "var(--accent)",
              }}
            />
          </div>
        </div>
      )}

      {deckResult && (
        <div className="panel-box">
          <div style={{ fontSize: 12, fontWeight: 600 }}>
            批次結果 · 總時長 {deckResult.total_duration_sec.toFixed(2)}s
          </div>
          {deckResult.archive_url && (
            <a
              href={resolveBlobUrl(deckResult.archive_url)}
              download={`${deckResult.job_id}.zip`}
              className="action-btn action-btn-primary"
              style={{ textDecoration: "none", justifyContent: "center" }}
            >
              下載完整 ZIP 音檔包
            </a>
          )}
          {deckResult.items.map((item) => (
            <div
              key={item.item_id}
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                borderTop: "1px solid var(--border)",
                paddingTop: 6,
                fontSize: 12,
              }}
            >
              <span style={{ fontFamily: "var(--font-mono)" }}>
                {item.item_id} ({item.duration_sec.toFixed(2)}s)
              </span>
              <div style={{ display: "flex", gap: 6 }}>
                <a
                  href={resolveBlobUrl(item.audio_url)}
                  download={`${item.item_id}.wav`}
                  className="action-btn"
                  style={{
                    height: 28,
                    fontSize: 12,
                    textDecoration: "none",
                  }}
                >
                  WAV
                </a>
                {item.srt_url && (
                  <a
                    href={resolveBlobUrl(item.srt_url)}
                    download={`${item.item_id}.srt`}
                    className="action-btn"
                    style={{
                      height: 28,
                      fontSize: 12,
                      textDecoration: "none",
                    }}
                  >
                    SRT
                  </a>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </>
  );
}

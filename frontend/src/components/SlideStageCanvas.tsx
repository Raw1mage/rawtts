"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import type { SlideRecord } from "@/lib/types";

export const SLIDE_RUNTIME_CSS = `
*,*::before,*::after{box-sizing:border-box}
html,body{margin:0;padding:0;width:1280px;height:720px;overflow:hidden;background:#0f172a;color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans TC","PingFang TC","Microsoft JhengHei",sans-serif;-webkit-font-smoothing:antialiased}
.slide-root{width:1280px;height:720px;padding:48px 56px;display:flex;flex-direction:column;justify-content:space-between;background:linear-gradient(180deg,#0f172a 0%,#111827 100%);position:relative}
.slide-header{display:flex;align-items:baseline;justify-content:space-between;gap:16px;border-bottom:1px solid #334155;padding-bottom:16px;margin-bottom:24px}
.slide-title{font-size:34px;font-weight:700;line-height:1.25;color:#f8fafc;margin:0;letter-spacing:-0.01em}
.slide-kicker{font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:0.08em;color:#38bdf8;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.slide-body{flex:1;min-height:0;display:flex;flex-direction:column;gap:18px;font-size:20px;line-height:1.55;color:#e2e8f0}
.slide-footer{display:flex;align-items:center;justify-content:space-between;border-top:1px solid #1e293b;padding-top:12px;margin-top:16px;font-size:13px;color:#94a3b8;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
h1,h2,h3,h4,p,ul,ol{margin:0}
h1{font-size:40px;font-weight:700;line-height:1.2;color:#f8fafc}
h2{font-size:28px;font-weight:700;line-height:1.3;color:#f1f5f9}
h3{font-size:22px;font-weight:600;line-height:1.35;color:#38bdf8}
ul,ol{padding-left:26px;display:flex;flex-direction:column;gap:10px}
li{line-height:1.5}
strong{color:#ffffff;font-weight:700}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;background:#1e293b;border:1px solid #334155;border-radius:4px}
code{padding:2px 6px;font-size:0.9em;color:#7dd3fc}
pre{padding:14px 16px;font-size:15px;overflow:hidden;white-space:pre-wrap;color:#e2e8f0}
table{width:100%;border-collapse:collapse;font-size:17px}
th,td{border:1px solid #334155;padding:10px 14px;text-align:left;vertical-align:top}
th{background:#1e293b;color:#f8fafc;font-weight:600}
td{background:#0f172a;color:#cbd5e1}
blockquote{margin:0;padding:14px 20px;border-left:4px solid #38bdf8;background:#1e293b;color:#e2e8f0;border-radius:0 6px 6px 0}
svg{max-width:100%;height:auto;display:block}
.flex{display:flex}.flex-col{flex-direction:column}.flex-row{flex-direction:row}.flex-wrap{flex-wrap:wrap}.flex-1{flex:1}
.items-center{align-items:center}.items-start{align-items:flex-start}.justify-between{justify-content:space-between}.justify-center{justify-content:center}
.grid{display:grid}.grid-cols-2{grid-template-columns:repeat(2,minmax(0,1fr))}.grid-cols-3{grid-template-columns:repeat(3,minmax(0,1fr))}.grid-cols-4{grid-template-columns:repeat(4,minmax(0,1fr))}
.gap-2{gap:8px}.gap-3{gap:12px}.gap-4{gap:16px}.gap-6{gap:24px}.gap-8{gap:32px}
.p-3{padding:12px}.p-4{padding:16px}.p-5{padding:20px}.p-6{padding:24px}.p-8{padding:32px}
.px-3{padding-left:12px;padding-right:12px}.py-1{padding-top:4px;padding-bottom:4px}.py-2{padding-top:8px;padding-bottom:8px}
.mt-2{margin-top:8px}.mt-4{margin-top:16px}.mb-2{margin-bottom:8px}.mb-4{margin-bottom:16px}
.rounded{border-radius:4px}.rounded-md{border-radius:6px}.rounded-lg{border-radius:8px}
.border{border:1px solid #334155}.border-sky{border-color:#0284c7}.border-emerald{border-color:#059669}.border-amber{border-color:#d97706}
.bg-slate-900{background:#0f172a}.bg-slate-800{background:#1e293b}.bg-card{background:#1e293b;border:1px solid #334155;border-radius:8px;padding:18px}
.text-sm{font-size:14px}.text-base{font-size:18px}.text-lg{font-size:22px}.text-xl{font-size:26px}.text-2xl{font-size:30px}.text-3xl{font-size:36px}.text-4xl{font-size:44px}
.font-bold{font-weight:700}.font-semibold{font-weight:600}.font-mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.text-slate-100{color:#f1f5f9}.text-slate-300{color:#cbd5e1}.text-slate-400{color:#94a3b8}
.text-sky-400{color:#38bdf8}.text-emerald-400{color:#34d399}.text-amber-400{color:#fbbf24}.text-rose-400{color:#fb7185}
.badge{display:inline-block;padding:3px 10px;border-radius:4px;font-size:13px;font-weight:600;background:#1e293b;border:1px solid #334155;color:#7dd3fc}
.kpi-value{font-size:42px;font-weight:700;line-height:1.1;color:#38bdf8;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.kpi-label{font-size:14px;color:#94a3b8;margin-top:6px}
`;

const CSP_META =
  "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src 'none'; connect-src 'none'; script-src 'none'; form-action 'none';";

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * Builds an isolated srcDoc HTML document for a single 1280x720 slide.
 * Enforces zero-script CSP and embeds local utility CSS without external CDNs.
 */
export function buildSandboxedSrcdoc(
  slide: SlideRecord,
  index: number,
  total: number,
): string {
  const safeTitle = escapeHtml(slide.title || "未命名投影片");
  const safeHint = escapeHtml(slide.layout_hint || "slide");
  return `<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<meta http-equiv="Content-Security-Policy" content="${CSP_META}" />
<style>${SLIDE_RUNTIME_CSS}</style>
</head>
<body>
  <div class="slide-root">
    <header class="slide-header">
      <h1 class="slide-title">${safeTitle}</h1>
      <span class="slide-kicker">${safeHint}</span>
    </header>
    <main class="slide-body">${slide.body_html || ""}</main>
    <footer class="slide-footer">
      <span>SLIDE ${index + 1} / ${Math.max(1, total)}</span>
      <span>REV ${slide.revision}</span>
    </footer>
  </div>
</body>
</html>`;
}

export interface SlideSovereigntyState {
  slides: SlideRecord[];
  selectedIndex: number;
  autoFollow: boolean;
  hasUnseenLatest: boolean;
}

/**
 * Pure state transition for incoming SSE slide updates preserving user viewport sovereignty.
 */
export function applySlideUpdateWithSovereignty(
  state: SlideSovereigntyState,
  incomingSlides: SlideRecord[],
  deletedSlideIds: string[] = [],
): SlideSovereigntyState {
  const map = new Map(state.slides.map((s) => [s.slide_id, s]));
  for (const id of deletedSlideIds) map.delete(id);
  for (const s of incomingSlides) map.set(s.slide_id, s);
  const sorted = Array.from(map.values()).sort((a, b) =>
    a.order_index !== b.order_index
      ? a.order_index - b.order_index
      : a.slide_id.localeCompare(b.slide_id),
  );
  if (sorted.length === 0) {
    return {
      slides: sorted,
      selectedIndex: 0,
      autoFollow: state.autoFollow,
      hasUnseenLatest: false,
    };
  }
  if (state.autoFollow) {
    return {
      slides: sorted,
      selectedIndex: sorted.length - 1,
      autoFollow: true,
      hasUnseenLatest: false,
    };
  }
  return {
    slides: sorted,
    selectedIndex: Math.max(0, Math.min(state.selectedIndex, sorted.length - 1)),
    autoFollow: false,
    hasUnseenLatest: true,
  };
}

/**
 * Pure state transition when user manually selects a slide index.
 */
export function selectSlideWithSovereignty(
  state: SlideSovereigntyState,
  idx: number,
): SlideSovereigntyState {
  const pauseAuto = state.slides.length > 0 && idx < state.slides.length - 1 && state.autoFollow;
  const clearUnseen = state.slides.length > 0 && idx === state.slides.length - 1;
  return {
    ...state,
    selectedIndex: idx,
    autoFollow: pauseAuto ? false : state.autoFollow,
    hasUnseenLatest: clearUnseen ? false : state.hasUnseenLatest,
  };
}

/**
 * Pure state transition when user clicks "跳至最新".
 */
export function jumpToLatestWithSovereignty(
  state: SlideSovereigntyState,
): SlideSovereigntyState {
  return {
    ...state,
    selectedIndex: state.slides.length > 0 ? state.slides.length - 1 : 0,
    autoFollow: true,
    hasUnseenLatest: false,
  };
}

export interface SlideStageCanvasProps {
  slides: SlideRecord[];
  deckRevision: number;
  selectedIndex: number;
  autoFollow: boolean;
  hasUnseenLatest: boolean;
  onSelectIndex: (index: number) => void;
  onToggleAutoFollow: () => void;
  onJumpToLatest: () => void;
}

export function SlideStageCanvas({
  slides,
  deckRevision,
  selectedIndex,
  autoFollow,
  hasUnseenLatest,
  onSelectIndex,
  onToggleAutoFollow,
  onJumpToLatest,
}: SlideStageCanvasProps) {
  const stageBoxRef = useRef<HTMLDivElement | null>(null);
  const frameWrapRef = useRef<HTMLDivElement | null>(null);
  const [scale, setScale] = useState(0.5);
  const [codeDrawerOpen, setCodeDrawerOpen] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const safeIndex =
    slides.length === 0 ? 0 : Math.max(0, Math.min(selectedIndex, slides.length - 1));
  const activeSlide = slides[safeIndex] ?? null;

  useEffect(() => {
    const el = frameWrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const updateScale = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      const sx = rect.width / 1280;
      const sy = rect.height / 720;
      setScale(Math.max(0.15, Math.min(sx, sy)));
    };
    updateScale();
    const ro = new ResizeObserver(updateScale);
    ro.observe(el);
    return () => ro.disconnect();
  }, [isFullscreen]);

  useEffect(() => {
    const onFsChange = () => {
      setIsFullscreen(document.fullscreenElement === stageBoxRef.current);
    };
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (slides.length === 0) return;
      if (e.key === "ArrowLeft" && safeIndex > 0) {
        e.preventDefault();
        onSelectIndex(safeIndex - 1);
      } else if (e.key === "ArrowRight" && safeIndex < slides.length - 1) {
        e.preventDefault();
        onSelectIndex(safeIndex + 1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [safeIndex, slides.length, onSelectIndex]);

  const srcDoc = useMemo(() => {
    if (!activeSlide) return "";
    return buildSandboxedSrcdoc(activeSlide, safeIndex, slides.length);
  }, [activeSlide, safeIndex, slides.length]);

  const toggleFullscreen = async () => {
    const box = stageBoxRef.current;
    if (!box) return;
    try {
      if (document.fullscreenElement === box) {
        await document.exitFullscreen();
      } else if (box.requestFullscreen) {
        await box.requestFullscreen();
      }
    } catch {
      // Ignore fullscreen denial
    }
  };

  return (
    <section ref={stageBoxRef} className="meeting-stage-panel" aria-label="即時簡報畫布">
      <div className="meeting-stage-bar">
        <div className="toolbar-group">
          <span className="cell-primary">
            即時簡報畫布 · {slides.length > 0 ? `${safeIndex + 1} / ${slides.length}` : "0 / 0"}
          </span>
          <span className="cell-subline">Rev {deckRevision}</span>
          {hasUnseenLatest && slides.length > 0 && (
            <button
              type="button"
              className="action-btn action-btn-primary"
              onClick={onJumpToLatest}
            >
              有新投影片 #{slides.length} · 點擊跟隨
            </button>
          )}
        </div>

        <div className="toolbar-group">
          <button
            type="button"
            className="action-btn"
            disabled={safeIndex <= 0}
            onClick={() => onSelectIndex(safeIndex - 1)}
            aria-label="上一頁投影片"
          >
            上一頁
          </button>
          <button
            type="button"
            className="action-btn"
            disabled={safeIndex >= slides.length - 1}
            onClick={() => onSelectIndex(safeIndex + 1)}
            aria-label="下一頁投影片"
          >
            下一頁
          </button>
          <button
            type="button"
            className={`action-btn ${autoFollow ? "action-btn-primary" : ""}`}
            aria-pressed={autoFollow}
            onClick={onToggleAutoFollow}
          >
            {autoFollow ? "自動跟隨：開" : "自動跟隨：暫停"}
          </button>
          <button
            type="button"
            className="action-btn"
            aria-expanded={codeDrawerOpen}
            disabled={!activeSlide}
            onClick={() => setCodeDrawerOpen((prev) => !prev)}
          >
            檢視原始碼
          </button>
          <button
            type="button"
            className="action-btn"
            disabled={!activeSlide}
            onClick={() => void toggleFullscreen()}
          >
            {isFullscreen ? "結束全螢幕" : "全螢幕"}
          </button>
        </div>
      </div>

      <div ref={frameWrapRef} className="meeting-iframe-wrap">
        {activeSlide ? (
          <div
            className="meeting-iframe-scaler"
            style={{
              width: 1280,
              height: 720,
              transform: `translate(-50%, -50%) scale(${scale})`,
            }}
          >
            <iframe
              title={`Slide ${safeIndex + 1}: ${activeSlide.title}`}
              sandbox=""
              referrerPolicy="no-referrer"
              srcDoc={srcDoc}
              className="meeting-sandbox-iframe"
            />
          </div>
        ) : (
          <div className="empty-state">
            尚未產生投影片。開始會議實錄或點擊「立即更新投影片」後，系統將在此沙箱畫布即時呈現。
          </div>
        )}
      </div>

      {slides.length > 0 && (
        <div className="meeting-slide-strip" role="tablist" aria-label="投影片列表">
          {slides.map((s, idx) => (
            <button
              key={s.slide_id}
              type="button"
              role="tab"
              aria-selected={idx === safeIndex}
              className={`meeting-slide-chip ${idx === safeIndex ? "is-active" : ""}`}
              onClick={() => onSelectIndex(idx)}
            >
              <span className="meeting-slide-num">#{idx + 1}</span>
              <span className="meeting-slide-name">{s.title || s.slide_id}</span>
            </button>
          ))}
        </div>
      )}

      {codeDrawerOpen && activeSlide && (
        <div className="meeting-code-drawer">
          <div className="meeting-code-header">
            <span className="cell-primary">
              已消毒 HTML / SVG 原始碼（{activeSlide.slide_id} · Rev {activeSlide.revision}）
            </span>
            <button
              type="button"
              className="action-btn"
              onClick={() => setCodeDrawerOpen(false)}
            >
              收合
            </button>
          </div>
          {activeSlide.speaker_notes && (
            <p className="cell-subline">講者備忘：{activeSlide.speaker_notes}</p>
          )}
          <pre className="meeting-code-pre">{activeSlide.body_html}</pre>
        </div>
      )}
    </section>
  );
}

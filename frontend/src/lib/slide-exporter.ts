import { SLIDE_RUNTIME_CSS } from "@/components/SlideStageCanvas";
import type { SlideRecord } from "./types";

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * Builds a self-contained offline HTML presentation deck with embedded local
 * utility CSS, ArrowLeft/ArrowRight navigation, and @media print 1280x720
 * landscape rules for browser Print-to-PDF (zero external CDN links).
 */
export function buildStandaloneDeckHtml(
  title: string,
  slides: SlideRecord[],
): string {
  const safeDeckTitle = escapeHtml(title.trim() || "RawTTS 會議簡報");
  const total = Math.max(1, slides.length);
  const renderedSlides = slides
    .map((s, idx) => {
      const safeTitle = escapeHtml(s.title || `投影片 ${idx + 1}`);
      const safeHint = escapeHtml(s.layout_hint || "slide");
      const safeNotes = s.speaker_notes
        ? `<aside class="deck-notes" aria-label="講者備忘"><strong>講者備忘：</strong>${escapeHtml(s.speaker_notes)}</aside>`
        : "";
      return `<section class="deck-slide ${idx === 0 ? "is-active" : ""}" data-index="${idx}">
  <div class="slide-root">
    <header class="slide-header">
      <h1 class="slide-title">${safeTitle}</h1>
      <span class="slide-kicker">${safeHint}</span>
    </header>
    <main class="slide-body">${s.body_html || ""}</main>
    <footer class="slide-footer">
      <span>${safeDeckTitle}</span>
      <span>SLIDE ${idx + 1} / ${total} · REV ${s.revision}</span>
    </footer>
  </div>
  ${safeNotes}
</section>`;
    })
    .join("\n");

  const deckCss = `
${SLIDE_RUNTIME_CSS}
html,body{width:100%;height:100%;overflow:auto;background:#020617}
.deck-toolbar{position:sticky;top:0;z-index:20;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 18px;background:#0f172a;border-bottom:1px solid #334155;color:#f8fafc;font-size:14px}
.deck-toolbar-btn{padding:6px 12px;border:1px solid #475569;background:#1e293b;color:#f8fafc;border-radius:4px;cursor:pointer;font-size:13px}
.deck-toolbar-btn:hover{background:#334155}
.deck-stage{display:flex;flex-direction:column;align-items:center;padding:24px 16px;gap:24px}
.deck-slide{display:none;flex-direction:column;align-items:center;gap:12px}
.deck-slide.is-active{display:flex}
.deck-slide .slide-root{border:1px solid #334155;box-shadow:0 10px 30px rgba(0,0,0,0.45)}
.deck-notes{width:1280px;max-width:100%;padding:12px 16px;background:#0f172a;border:1px solid #334155;color:#cbd5e1;font-size:14px;border-radius:6px}
@media print{
  @page{size:1280px 720px landscape;margin:0}
  html,body{width:1280px;height:720px;background:#0f172a;overflow:visible}
  .deck-toolbar,.deck-notes{display:none!important}
  .deck-stage{padding:0;gap:0;display:block}
  .deck-slide{display:block!important;page-break-after:always;break-after:page}
  .deck-slide:last-child{page-break-after:auto;break-after:auto}
  .deck-slide .slide-root{border:none;box-shadow:none}
}
`;

  const deckScript = `
(function(){
  var slides = Array.prototype.slice.call(document.querySelectorAll('.deck-slide'));
  var counter = document.getElementById('deck-counter');
  var idx = 0;
  function show(next){
    if(slides.length === 0) return;
    idx = Math.max(0, Math.min(next, slides.length - 1));
    for(var i=0;i<slides.length;i++){
      slides[i].classList.toggle('is-active', i === idx);
    }
    if(counter) counter.textContent = (idx + 1) + ' / ' + slides.length;
  }
  document.getElementById('btn-prev').addEventListener('click', function(){ show(idx - 1); });
  document.getElementById('btn-next').addEventListener('click', function(){ show(idx + 1); });
  document.getElementById('btn-print').addEventListener('click', function(){ window.print(); });
  window.addEventListener('keydown', function(e){
    if(e.key === 'ArrowLeft'){ e.preventDefault(); show(idx - 1); }
    else if(e.key === 'ArrowRight' || e.key === ' '){ e.preventDefault(); show(idx + 1); }
  });
  show(0);
})();
`;

  return `<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>${safeDeckTitle}</title>
<style>${deckCss}</style>
</head>
<body>
  <div class="deck-toolbar">
    <div><strong>${safeDeckTitle}</strong> · <span id="deck-counter">1 / ${total}</span></div>
    <div style="display:flex;gap:8px">
      <button id="btn-prev" class="deck-toolbar-btn" type="button">上一頁 (←)</button>
      <button id="btn-next" class="deck-toolbar-btn" type="button">下一頁 (→)</button>
      <button id="btn-print" class="deck-toolbar-btn" type="button">列印 / PDF</button>
    </div>
  </div>
  <main class="deck-stage">
    ${renderedSlides}
  </main>
  <script>${deckScript}</script>
</body>
</html>`;
}

/**
 * Triggers a browser download of the standalone offline HTML deck,
 * or opens a printable window when `printAfter` is true.
 */
export function downloadStandaloneDeckHtml(
  title: string,
  slides: SlideRecord[],
  options?: { printAfter?: boolean },
): void {
  if (typeof window === "undefined" || slides.length === 0) return;
  const html = buildStandaloneDeckHtml(title, slides);
  const blob = new Blob([html], { type: "text/html;charset=utf-8" });
  const url = URL.createObjectURL(blob);

  if (options?.printAfter) {
    const win = window.open(url, "_blank", "noopener");
    if (win) {
      win.addEventListener("load", () => {
        win.print();
      });
    }
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    return;
  }

  const slug =
    title
      .trim()
      .replace(/[^\w\u4e00-\u9fff-]+/g, "-")
      .replace(/^-+|-+$/g, "") || "meeting-slides";
  const a = document.createElement("a");
  a.href = url;
  a.download = `${slug}.html`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

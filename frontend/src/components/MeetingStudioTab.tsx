"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { SlideStageCanvas, applySlideUpdateWithSovereignty, jumpToLatestWithSovereignty, selectSlideWithSovereignty } from "@/components/SlideStageCanvas";
import {
  ApiError, abortMeetingAgent, createMeeting, getMeeting,
  listMeetings, stopMeeting, triggerMeetingAgent,
} from "@/lib/api";
import {
  type AudioSourceMode, isDisplayMediaAudioSupported,
  MeetingAudioCapturer, MeetingAudioError, type MeetingAudioTelemetry,
} from "@/lib/meeting-audio";
import {
  MeetingAudioStreamer, type MeetingSseConnectionState,
  type MeetingWsState, type MeetingWsTelemetry, subscribeMeetingEvents,
} from "@/lib/meeting-stream";
import { downloadStandaloneDeckHtml } from "@/lib/slide-exporter";
import type {
  MeetingAgentProvider, MeetingAsrProvider, MeetingRecord,
  MeetingTranscriptUtterance, SlideRecord,
} from "@/lib/types";

interface MeetingStudioTabProps {
  tenantId: string;
  onNotify: (message: string, isError?: boolean) => void;
}

const INIT_AUDIO_TEL: MeetingAudioTelemetry = {
  rms: 0, peak: 0, clipped: false, totalDurationMs: 0, framesEmitted: 0,
};

function formatMs(ms: number): string {
  const sec = Math.max(0, Math.floor(ms / 1000));
  return `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
}

function sortSlides(items: SlideRecord[]): SlideRecord[] {
  return [...items].sort((a, b) => a.order_index - b.order_index);
}

function errMsg(err: unknown, fallback: string): string {
  if (err instanceof MeetingAudioError) return `[${err.code}] ${err.message}`;
  if (err instanceof ApiError) return `[${err.errorCode}] ${err.message}`;
  return err instanceof Error ? err.message : fallback;
}

export function MeetingStudioTab({ tenantId, onNotify }: MeetingStudioTabProps) {
  const [meetings, setMeetings] = useState<MeetingRecord[]>([]);
  const [activeMeeting, setActiveMeeting] = useState<MeetingRecord | null>(null);
  const [titleInput, setTitleInput] = useState("產品週會即時簡報");
  const [sourceMode, setSourceMode] = useState<AudioSourceMode>("mic");
  const [asrProvider, setAsrProvider] = useState<MeetingAsrProvider>("mock");
  const [agentProvider, setAgentProvider] = useState<MeetingAgentProvider>("mock");
  const [utterances, setUtterances] = useState<MeetingTranscriptUtterance[]>([]);
  const [partialUtterance, setPartialUtterance] = useState<MeetingTranscriptUtterance | null>(null);
  const [slides, setSlides] = useState<SlideRecord[]>([]);
  const [deckRevision, setDeckRevision] = useState(0);
  const [selectedSlideIdx, setSelectedSlideIdx] = useState(0);
  const [autoFollow, setAutoFollow] = useState(true);
  const [hasUnseenLatest, setHasUnseenLatest] = useState(false);
  const [recording, setRecording] = useState(false);
  const [busyAction, setBusyAction] = useState(false);
  const [wsState, setWsState] = useState<MeetingWsState>("idle");
  const [sseState, setSseState] = useState<MeetingSseConnectionState>("idle");
  const [agentStatus, setAgentStatus] = useState("idle");
  const [audioTel, setAudioTel] = useState<MeetingAudioTelemetry>(INIT_AUDIO_TEL);
  const [wsTel, setWsTel] = useState<MeetingWsTelemetry>({ bufferedAmount: 0, framesSent: 0, framesDropped: 0 });
  const [scrollLocked, setScrollLocked] = useState(false);

  const capturerRef = useRef<MeetingAudioCapturer | null>(null);
  const streamerRef = useRef<MeetingAudioStreamer | null>(null);
  const sseUnsubRef = useRef<(() => void) | null>(null);
  const autoFollowRef = useRef(true);
  const selectedSlideIdxRef = useRef(0);
  const feedRef = useRef<HTMLDivElement | null>(null);
  const displaySupported = typeof window !== "undefined" && isDisplayMediaAudioSupported();

  useEffect(() => { autoFollowRef.current = autoFollow; }, [autoFollow]);
  useEffect(() => { selectedSlideIdxRef.current = selectedSlideIdx; }, [selectedSlideIdx]);

  const cleanupMedia = useCallback(() => {
    capturerRef.current?.stop();
    capturerRef.current = null;
    streamerRef.current?.close();
    streamerRef.current = null;
    setRecording(false);
  }, []);

  useEffect(() => () => {
    cleanupMedia();
    sseUnsubRef.current?.();
    sseUnsubRef.current = null;
  }, [cleanupMedia]);

  const loadMeetingList = useCallback(async () => {
    try { setMeetings(await listMeetings(tenantId)); } catch { /* non-blocking */ }
  }, [tenantId]);

  useEffect(() => { void loadMeetingList(); }, [loadMeetingList]);

  useEffect(() => {
    if (!scrollLocked && feedRef.current) feedRef.current.scrollTop = feedRef.current.scrollHeight;
  }, [utterances, partialUtterance, scrollLocked]);

  const bindSse = useCallback((meetingId: string) => {
    sseUnsubRef.current?.();
    sseUnsubRef.current = subscribeMeetingEvents({
      tenantId,
      meetingId,
      onStateChange: setSseState,
      onMeetingState: (m) => { setActiveMeeting(m); setDeckRevision(m.deck_revision); },
      onTranscriptPartial: setPartialUtterance,
      onTranscriptFinal: (utt) => {
        setPartialUtterance((p) => (p?.utterance_id === utt.utterance_id ? null : p));
        setUtterances((prev) => {
          const idx = prev.findIndex((x) => x.utterance_id === utt.utterance_id);
          if (idx < 0) return [...prev, utt];
          const copy = [...prev];
          copy[idx] = utt;
          return copy;
        });
      },
      onAgentStatus: (p) => setAgentStatus(p.status || "idle"),
      onSlideUpdated: (p) => {
        if (typeof p.deck_revision === "number") setDeckRevision(p.deck_revision);
        setSlides((prev) => {
          const next = applySlideUpdateWithSovereignty(
            { slides: prev, selectedIndex: selectedSlideIdxRef.current, autoFollow: autoFollowRef.current, hasUnseenLatest: false },
            p.slides ?? [], p.deleted_slide_ids ?? [],
          );
          if (next.slides.length > 0) { setSelectedSlideIdx(next.selectedIndex); setHasUnseenLatest(next.hasUnseenLatest); }
          return next.slides;
        });
      },
      onError: (e) => onNotify(`[${e.error_code ?? "MEETING_ERROR"}] ${e.error_message ?? "會議串流發生錯誤"}`, true),
    });
  }, [tenantId, onNotify]);

  const handleSelectExisting = async (meetingId: string) => {
    if (!meetingId) return;
    cleanupMedia();
    try {
      const detail = await getMeeting(tenantId, meetingId);
      setActiveMeeting(detail.meeting);
      setTitleInput(detail.meeting.title);
      setUtterances(detail.utterances ?? []);
      setPartialUtterance(null);
      const sorted = sortSlides(detail.slides ?? []);
      setSlides(sorted);
      setDeckRevision(detail.meeting.deck_revision);
      setSelectedSlideIdx(sorted.length > 0 ? sorted.length - 1 : 0);
      setHasUnseenLatest(false);
      bindSse(detail.meeting.meeting_id);
    } catch (err) {
      onNotify(errMsg(err, "載入會議紀錄失敗"), true);
    }
  };

  const handleStart = async () => {
    setBusyAction(true);
    try {
      const created = await createMeeting(tenantId, {
        title: titleInput.trim() || "未命名會議",
        source_mode: sourceMode,
        asr_provider: asrProvider,
        agent_provider: agentProvider,
        diarization_enabled: true,
      });
      setActiveMeeting(created);
      setUtterances([]);
      setPartialUtterance(null);
      setSlides([]);
      setDeckRevision(0);
      setSelectedSlideIdx(0);
      setAutoFollow(true);
      setHasUnseenLatest(false);
      setAgentStatus("idle");
      bindSse(created.meeting_id);

      const streamer = new MeetingAudioStreamer();
      streamerRef.current = streamer;
      await streamer.connect({
        meetingId: created.meeting_id,
        tenantId,
        sourceMode,
        onStateChange: setWsState,
        onTelemetry: setWsTel,
        onBackpressureDrop: (tel) => {
          setWsTel(tel);
          onNotify(`音訊網路壅塞，已略過 ${tel.framesDropped} 幀以維持低延遲`, true);
        },
      });

      const capturer = new MeetingAudioCapturer();
      capturerRef.current = capturer;
      await capturer.start(sourceMode, {
        onFrame: (frame) => streamer.sendFrame(frame),
        onTelemetry: setAudioTel,
        onTrackEnded: (src) => {
          onNotify(`${src === "tab" ? "分頁音訊" : "麥克風"}軌已中斷`, true);
          cleanupMedia();
        },
      });
      setRecording(true);
      void loadMeetingList();
    } catch (err) {
      cleanupMedia();
      onNotify(errMsg(err, "啟動會議實錄失敗"), true);
    } finally {
      setBusyAction(false);
    }
  };

  const handleStop = async () => {
    setBusyAction(true);
    cleanupMedia();
    if (activeMeeting) {
      try {
        setActiveMeeting(await stopMeeting(tenantId, activeMeeting.meeting_id));
        void loadMeetingList();
      } catch (err) {
        onNotify(errMsg(err, "停止會議失敗"), true);
      }
    }
    setBusyAction(false);
  };

  const handleTriggerAgent = async () => {
    if (!activeMeeting) return;
    try {
      await triggerMeetingAgent(tenantId, activeMeeting.meeting_id);
      onNotify("已送出立即更新投影片請求");
    } catch (err) { onNotify(errMsg(err, "觸發投影片更新失敗"), true); }
  };

  const handleAbortAgent = async () => {
    if (!activeMeeting) return;
    try {
      await abortMeetingAgent(tenantId, activeMeeting.meeting_id);
      setAgentStatus("aborted");
      onNotify("已中止進行中的投影片生成");
    } catch (err) { onNotify(errMsg(err, "中止生成失敗"), true); }
  };

  const handleSelectSlide = (idx: number) => {
    const next = selectSlideWithSovereignty({ slides, selectedIndex: selectedSlideIdx, autoFollow, hasUnseenLatest }, idx);
    setSelectedSlideIdx(next.selectedIndex); setAutoFollow(next.autoFollow); setHasUnseenLatest(next.hasUnseenLatest);
  };

  const rmsDbfs = audioTel.rms > 0 ? Math.max(-96, 20 * Math.log10(audioTel.rms)) : -96;
  const levelPct = Math.max(0, Math.min(100, Math.round(((rmsDbfs + 60) / 60) * 100)));

  return (
    <div className="meeting-workbench">
      <div className="meeting-controls-bar">
        <div className="toolbar-group">
          <input
            type="text"
            className="text-input meeting-title-input"
            aria-label="會議標題"
            placeholder="輸入會議標題..."
            value={titleInput}
            disabled={recording}
            onChange={(e) => setTitleInput(e.target.value)}
          />
          {meetings.length > 0 && (
            <select
              className="select-ctrl"
              aria-label="切換歷史會議"
              value={activeMeeting?.meeting_id ?? ""}
              disabled={recording}
              onChange={(e) => void handleSelectExisting(e.target.value)}
            >
              <option value="">歷史會議（{meetings.length}）</option>
              {meetings.map((m) => (
                <option key={m.meeting_id} value={m.meeting_id}>{m.title} ({m.status})</option>
              ))}
            </select>
          )}
          <select className="select-ctrl" aria-label="收音來源" value={sourceMode} disabled={recording} onChange={(e) => setSourceMode(e.target.value as AudioSourceMode)}>
            <option value="mic">現場麥克風</option>
            <option value="mic_and_tab" disabled={!displaySupported}>
              線上會議混音{displaySupported ? "" : "（此瀏覽器不支援）"}
            </option>
          </select>
          <select className="select-ctrl" aria-label="即時辨識引擎" value={asrProvider} disabled={recording} onChange={(e) => setAsrProvider(e.target.value as MeetingAsrProvider)}>
            <option value="mock">ASR: Mock</option>
            <option value="vertex-stt-v2">ASR: Vertex STT v2</option>
            <option value="gemini-live">ASR: Gemini Live</option>
            <option value="openai-realtime">ASR: OpenAI Realtime</option>
          </select>
          <select className="select-ctrl" aria-label="簡報生成引擎" value={agentProvider} disabled={recording} onChange={(e) => setAgentProvider(e.target.value as MeetingAgentProvider)}>
            <option value="mock">Agent: Mock</option>
            <option value="cmsgw">Agent: CMSAI (cmsgw)</option>
          </select>
        </div>

        <div className="toolbar-group">
          {!recording ? (
            <button type="button" className="action-btn action-btn-primary meeting-cta-btn" disabled={busyAction} onClick={() => void handleStart()}>
              開始實錄
            </button>
          ) : (
            <button type="button" className="action-btn action-btn-danger meeting-cta-btn" disabled={busyAction} onClick={() => void handleStop()}>
              停止實錄
            </button>
          )}
          <button type="button" className="action-btn" disabled={!activeMeeting} onClick={() => void handleTriggerAgent()}>立即更新投影片</button>
          <button type="button" className="action-btn" disabled={!activeMeeting || agentStatus !== "running"} onClick={() => void handleAbortAgent()}>中止生成</button>
          <button type="button" className="action-btn" disabled={slides.length === 0} onClick={() => downloadStandaloneDeckHtml(activeMeeting?.title ?? titleInput, slides)}>匯出 HTML</button>
          <button type="button" className="action-btn" disabled={slides.length === 0} onClick={() => downloadStandaloneDeckHtml(activeMeeting?.title ?? titleInput, slides, { printAfter: true })}>列印 / PDF</button>
        </div>
      </div>

      <div className="meeting-telemetry-strip">
        <span className="cell-subline">
          WS: <strong>{wsState}</strong> · SSE: <strong>{sseState}</strong> · Agent: <strong>{agentStatus}</strong>
        </span>
        <div className="meeting-meter-wrap" aria-label="即時收音音量">
          <div className="meeting-meter-track">
            <div className={`meeting-meter-fill ${audioTel.clipped ? "is-clipping" : ""}`} style={{ width: `${recording ? levelPct : 0}%` }} />
          </div>
          <span className="cell-subline">
            {recording ? `${rmsDbfs.toFixed(1)} dBFS` : "待機"}
            {wsTel.framesDropped > 0 ? ` · 略過 ${wsTel.framesDropped} 幀` : ""}
          </span>
        </div>
      </div>

      <div className="meeting-split-grid">
        <section className="meeting-transcript-pane" aria-label="即時逐字稿">
          <div className="meeting-pane-head">
            <span className="cell-primary">即時逐字稿（{utterances.length}）</span>
            {scrollLocked && (
              <button type="button" className="action-btn" onClick={() => setScrollLocked(false)}>回到底部</button>
            )}
          </div>
          <div
            ref={feedRef}
            className="meeting-transcript-feed"
            onScroll={(e) => {
              const el = e.currentTarget;
              setScrollLocked(el.scrollHeight - el.scrollTop - el.clientHeight >= 40);
            }}
          >
            {utterances.length === 0 && !partialUtterance ? (
              <div className="empty-state">尚未收到語音轉寫內容。</div>
            ) : (
              utterances.map((u) => (
                <article key={u.utterance_id} className="meeting-utt-row">
                  <div className="meeting-utt-meta">
                    <span className="badge-tag">{u.speaker_label}</span>
                    <span className="cell-subline">{formatMs(u.start_ms)}</span>
                  </div>
                  <p className="meeting-utt-text">{u.text}</p>
                </article>
              ))
            )}
          </div>
          {partialUtterance && (
            <div className="meeting-partial-bar" aria-live="polite">
              <span className="badge-tag">{partialUtterance.speaker_label}</span>
              <span className="meeting-partial-text">{partialUtterance.text}</span>
            </div>
          )}
        </section>

        <SlideStageCanvas
          slides={slides}
          deckRevision={deckRevision}
          selectedIndex={selectedSlideIdx}
          autoFollow={autoFollow}
          hasUnseenLatest={hasUnseenLatest}
          onSelectIndex={handleSelectSlide}
          onToggleAutoFollow={() => {
            setAutoFollow((prev) => {
              const next = !prev;
              if (next && slides.length > 0) { setSelectedSlideIdx(slides.length - 1); setHasUnseenLatest(false); }
              return next;
            });
          }}
          onJumpToLatest={() => {
            const next = jumpToLatestWithSovereignty({ slides, selectedIndex: selectedSlideIdx, autoFollow, hasUnseenLatest });
            setAutoFollow(next.autoFollow); setHasUnseenLatest(next.hasUnseenLatest); setSelectedSlideIdx(next.selectedIndex);
          }}
        />
      </div>
    </div>
  );
}

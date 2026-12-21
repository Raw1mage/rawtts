import type {
  AsrProviderName,
  BulkReviewRequest,
  BulkReviewResponse,
  CorpusSnapshot,
  CorpusSnapshotListResponse,
  CreateCorpusSnapshotResponse,
  HealthResponse,
  InviteCreateResponse,
  InvitePublicInfo,
  InviteUploadResponse,
  LanguageTag,
  LongAudioImport,
  LongAudioImportCreateResponse,
  LongAudioImportListResponse,
  PromptSetResponse,
  ProviderName,
  PublishVoiceResponse,
  ReviewStatus,
  SingingCoverListResponse,
  SingingCoverStartResponse,
  SingingJobRecord,
  SongGenerationListResponse,
  SongGenerationRequest,
  SongGenerationStartResponse,
  SynthesisDeckResponse,
  SynthesisEngine,
  SynthesisSingleResponse,
  TrainingEngine,
  TrainingHyperparams,
  TrainingJobListResponse,
  TrainingJobRecord,
  TrainingJobStartResponse,
  TrainingProviderName,
  UploadPromptSampleResponse,
  VoiceCheckpoint,
  VoiceCheckpointListResponse,
  VoiceProfile,
  VoiceSampleListResponse,
  VoiceSampleRecord,
  VoiceStatus,
  VoiceTranscribePreviewResponse,
} from "./types";

const TENANT_STORAGE_KEY = "rawtts_tenant_id_v1";

export function getBasePath(): string {
  const raw = process.env.NEXT_PUBLIC_BASE_PATH ?? "";
  return raw.replace(/\/+$/, "");
}

export function getApiBase(): string {
  const raw = process.env.NEXT_PUBLIC_API_BASE ?? getBasePath();
  return raw.replace(/\/+$/, "");
}

export function resolveBlobUrl(url: string | null | undefined): string {
  if (!url) return "";
  if (/^https?:\/\//i.test(url)) return url;
  const base = getApiBase();
  if (!base) return url;
  if (url === base || url.startsWith(`${base}/`)) return url;
  if (url.startsWith("/")) return `${base}${url}`;
  return `${base}/${url}`;
}

export function loadStoredTenant(): string {
  if (typeof window === "undefined") return "default";
  try {
    return window.localStorage.getItem(TENANT_STORAGE_KEY) || "default";
  } catch {
    return "default";
  }
}

export function saveStoredTenant(tenantId: string): void {
  if (typeof window === "undefined") return;
  try {
    const clean = tenantId.trim() || "default";
    window.localStorage.setItem(TENANT_STORAGE_KEY, clean);
  } catch {
    // Ignore storage errors
  }
}

export class ApiError extends Error {
  readonly status: number;
  readonly errorCode: string;

  constructor(status: number, errorCode: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
  }
}

const AUDIO_ERROR_HINTS: Record<string, string> = {
  AUDIO_TOO_SHORT: "音檔內容為空或未偵測到有效人聲，請確認麥克風有收音後重試",
  AUDIO_LOW_SNR:
    "環境雜訊過高或缺少安靜基底（需 SNR ≥ 18 dB；建議錄音前後各保留約 1 秒安靜停頓）",
  AUDIO_CLIPPED:
    "音量過大發生破音／削波，請離麥克風稍遠或調低輸入音量後重錄",
  AUDIO_FORMAT_UNSUPPORTED:
    "音檔格式不符（請上傳未壓縮 16-bit/24-bit PCM WAV、取樣率 ≥ 16 kHz）",
};

/** Format audio upload/validation ApiError with Traditional Chinese guidance and exact backend detail. */
export function formatAudioApiError(
  err: unknown,
  fallback = "上傳音檔失敗，請重試。",
): string {
  if (err instanceof ApiError) {
    const hint = AUDIO_ERROR_HINTS[err.errorCode];
    if (hint) {
      return `${hint}（[${err.errorCode}] ${err.message}）`;
    }
    return `[${err.errorCode}] ${err.message}`;
  }
  return err instanceof Error ? err.message : fallback;
}

async function requestJson<T>(
  path: string,
  options: {
    method?: string;
    tenantId?: string;
    body?: unknown;
    formData?: FormData;
  } = {},
): Promise<T> {
  const apiBase = getApiBase();
  const url = `${apiBase}${path.startsWith("/") ? path : `/${path}`}`;
  const headers: Record<string, string> = {};
  if (options.tenantId && options.tenantId.trim()) {
    headers["X-Tenant-Id"] = options.tenantId.trim();
  }
  let fetchBody: BodyInit | undefined;
  if (options.formData) {
    fetchBody = options.formData;
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    fetchBody = JSON.stringify(options.body);
  }

  const res = await fetch(url, {
    method: options.method ?? "GET",
    headers,
    body: fetchBody,
    cache: "no-store",
  });

  const text = await res.text();
  let parsed: Record<string, unknown> = {};
  if (text) {
    try {
      parsed = JSON.parse(text) as Record<string, unknown>;
    } catch {
      parsed = { message: text.slice(0, 200) };
    }
  }

  if (!res.ok) {
    const errCode =
      typeof parsed.error_code === "string"
        ? parsed.error_code
        : `HTTP_${res.status}`;
    let errMsg = `Request failed with HTTP ${res.status}`;
    if (typeof parsed.error_message === "string" && parsed.error_message) {
      errMsg = parsed.error_message;
    } else if (typeof parsed.message === "string" && parsed.message) {
      errMsg = parsed.message;
    } else if (typeof parsed.detail === "string" && parsed.detail) {
      errMsg = parsed.detail;
    } else if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
      errMsg = parsed.detail
        .map((item) => {
          if (item && typeof item === "object") {
            const rec = item as Record<string, unknown>;
            const loc = Array.isArray(rec.loc) ? rec.loc.join(".") : "";
            const msg = typeof rec.msg === "string" ? rec.msg : JSON.stringify(rec);
            return loc ? `${loc}: ${msg}` : msg;
          }
          return String(item);
        })
        .join("; ");
    }
    throw new ApiError(res.status, errCode, errMsg);
  }

  return parsed as T;
}

export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/health");
}

export async function listVoices(
  tenantId: string,
  status?: VoiceStatus | "",
): Promise<VoiceProfile[]> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const data = await requestJson<{ voices: VoiceProfile[] }>(
    `/api/voices${qs}`,
    { tenantId },
  );
  return data.voices;
}

export function createVoice(
  tenantId: string,
  payload: {
    display_name: string;
    language_tags: LanguageTag[];
    style_tags?: string[];
    default_speed?: number;
    pronunciation_dict?: Record<string, string>;
  },
): Promise<VoiceProfile> {
  return requestJson<VoiceProfile>("/api/voices", {
    method: "POST",
    tenantId,
    body: payload,
  });
}

export function updateVoiceProfile(
  tenantId: string,
  voiceId: string,
  patch: {
    ref_transcript?: string;
    display_name?: string;
    default_speed?: number;
  },
): Promise<VoiceProfile> {
  return requestJson<VoiceProfile>(
    `/api/voices/${encodeURIComponent(voiceId)}`,
    {
      method: "PATCH",
      tenantId,
      body: patch,
    },
  );
}

export function updateVoiceDictionary(
  tenantId: string,
  voiceId: string,
  pronunciationDict: Record<string, string>,
  replace = true,
): Promise<VoiceProfile> {
  return requestJson<VoiceProfile>(
    `/api/voices/${encodeURIComponent(voiceId)}/dictionary`,
    {
      method: "PATCH",
      tenantId,
      body: { pronunciation_dict: pronunciationDict, replace },
    },
  );
}

export function createVoiceInvite(
  tenantId: string,
  voiceId: string,
  payload: { ttl_hours?: number; prompt_script?: string[] | null } = {},
): Promise<InviteCreateResponse> {
  return requestJson<InviteCreateResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/invites`,
    {
      method: "POST",
      tenantId,
      body: payload,
    },
  );
}

export function publishVoice(
  tenantId: string,
  voiceId: string,
  payload: { ref_transcript?: string | null; default_speed?: number | null } = {},
): Promise<PublishVoiceResponse> {
  return requestJson<PublishVoiceResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/publish`,
    {
      method: "POST",
      tenantId,
      body: payload,
    },
  );
}

export function deleteVoice(
  tenantId: string,
  voiceId: string,
): Promise<{ deleted: boolean; voice_id: string }> {
  return requestJson<{ deleted: boolean; voice_id: string }>(
    `/api/voices/${encodeURIComponent(voiceId)}`,
    {
      method: "DELETE",
      tenantId,
    },
  );
}

export interface SynthesizeQualityParams {
  engine?: SynthesisEngine | string;
  checkpoint_id?: string | null;
  temperature?: number;
  top_p?: number;
  repetition_penalty?: number;
  chunk_length?: number;
  seed?: number;
}

export interface SynthesizeSingleRequest extends SynthesizeQualityParams {
  voice_id: string;
  text: string;
  speed?: number;
  provider?: ProviderName;
  dict_overrides?: Record<string, string>;
  preview?: boolean;
  sample_id?: string;
}

export interface SynthesizeDeckRequest extends SynthesizeQualityParams {
  voice_id: string;
  slides: Array<{ slide_id: string; text: string; notes?: string }>;
  speed?: number;
  provider?: ProviderName;
  dict_overrides?: Record<string, string>;
  sample_id?: string;
}

export function synthesizeSingle(
  tenantId: string,
  payload: SynthesizeSingleRequest,
): Promise<SynthesisSingleResponse> {
  const path = payload.preview ? "/api/synthesize/preview" : "/api/synthesize";
  return requestJson<SynthesisSingleResponse>(path, {
    method: "POST",
    tenantId,
    body: {
      voice_id: payload.voice_id,
      text: payload.text,
      speed: payload.speed,
      provider: payload.provider,
      dict_overrides: payload.dict_overrides,
      ...(payload.sample_id ? { sample_id: payload.sample_id } : {}),
      ...(payload.engine ? { engine: payload.engine } : {}),
      ...(payload.checkpoint_id !== undefined
        ? { checkpoint_id: payload.checkpoint_id }
        : {}),
      ...(payload.temperature !== undefined ? { temperature: payload.temperature } : {}),
      ...(payload.top_p !== undefined ? { top_p: payload.top_p } : {}),
      ...(payload.repetition_penalty !== undefined
        ? { repetition_penalty: payload.repetition_penalty }
        : {}),
      ...(payload.chunk_length !== undefined ? { chunk_length: payload.chunk_length } : {}),
      ...(payload.seed !== undefined ? { seed: payload.seed } : {}),
    },
  });
}

export function synthesizeDeck(
  tenantId: string,
  payload: SynthesizeDeckRequest,
): Promise<SynthesisDeckResponse> {
  return requestJson<SynthesisDeckResponse>("/api/synthesize/deck", {
    method: "POST",
    tenantId,
    body: payload,
  });
}

export function uploadVoiceSample(
  voiceId: string,
  payload: {
    referenceAudio: Blob;
    refTranscript: string;
    consentAudio?: Blob;
  },
  tenantId?: string,
): Promise<InviteUploadResponse> {
  const form = new FormData();
  form.append("reference_audio", payload.referenceAudio, "reference.wav");
  form.append("ref_transcript", payload.refTranscript);
  if (payload.consentAudio) {
    form.append("consent_audio", payload.consentAudio, "consent.wav");
  }
  return requestJson<InviteUploadResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/upload`,
    {
      method: "POST",
      tenantId,
      formData: form,
    },
  );
}

export function transcribeVoicePreview(
  tenantId: string,
  audioBlob: Blob,
): Promise<VoiceTranscribePreviewResponse> {
  const form = new FormData();
  form.append("audio", audioBlob, "preview.wav");
  return requestJson<VoiceTranscribePreviewResponse>(
    "/api/voices/transcribe-preview",
    {
      method: "POST",
      tenantId,
      formData: form,
    },
  );
}

export function getInvitePublic(inviteToken: string): Promise<InvitePublicInfo> {
  return requestJson<InvitePublicInfo>(
    `/api/invites/${encodeURIComponent(inviteToken)}`,
  );
}

export function uploadInviteAudio(
  inviteToken: string,
  payload: {
    referenceAudio: Blob;
    consentAudio?: Blob;
    refTranscript: string;
    consentCode?: string;
  },
): Promise<InviteUploadResponse> {
  const form = new FormData();
  form.append("reference_audio", payload.referenceAudio, "reference.wav");
  if (payload.consentAudio) {
    form.append("consent_audio", payload.consentAudio, "consent.wav");
  }
  form.append("ref_transcript", payload.refTranscript);
  if (payload.consentCode) {
    form.append("consent_code", payload.consentCode);
  }
  return requestJson<InviteUploadResponse>(
    `/api/invites/${encodeURIComponent(inviteToken)}/upload`,
    {
      method: "POST",
      formData: form,
    },
  );
}

export function fetchPromptSets(): Promise<PromptSetResponse> {
  return requestJson<PromptSetResponse>("/api/voices/prompt-sets");
}

export function fetchVoiceSamples(
  tenantId: string,
  voiceId: string,
  filters?: {
    reviewStatus?: ReviewStatus | "";
    sourceImportId?: string;
  },
): Promise<VoiceSampleListResponse> {
  const params = new URLSearchParams();
  if (filters?.reviewStatus) {
    params.set("review_status", filters.reviewStatus);
  }
  if (filters?.sourceImportId) {
    params.set("source_import_id", filters.sourceImportId);
  }
  const query = params.toString();
  return requestJson<VoiceSampleListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/samples${query ? `?${query}` : ""}`,
    { tenantId },
  );
}

export function uploadPromptSample(
  tenantId: string,
  voiceId: string,
  payload: {
    referenceAudio: Blob;
    promptId: string;
    transcript: string;
    styleTag: string;
    title: string;
    setPrimary?: boolean;
  },
): Promise<UploadPromptSampleResponse> {
  const form = new FormData();
  form.append("reference_audio", payload.referenceAudio, `${payload.promptId}.wav`);
  form.append("prompt_id", payload.promptId);
  form.append("transcript", payload.transcript);
  form.append("style_tag", payload.styleTag);
  form.append("title", payload.title);
  if (payload.setPrimary !== undefined) {
    form.append("set_primary", payload.setPrimary ? "true" : "false");
  }
  return requestJson<UploadPromptSampleResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/samples`,
    {
      method: "POST",
      tenantId,
      formData: form,
    },
  );
}

export function setPrimaryVoiceSample(
  tenantId: string,
  voiceId: string,
  sampleId: string,
): Promise<{ sample: VoiceSampleRecord; voice: VoiceProfile }> {
  return requestJson<{ sample: VoiceSampleRecord; voice: VoiceProfile }>(
    `/api/voices/${encodeURIComponent(voiceId)}/samples/${encodeURIComponent(sampleId)}/primary`,
    {
      method: "POST",
      tenantId,
    },
  );
}

export function deleteVoiceSample(
  tenantId: string,
  voiceId: string,
  sampleId: string,
): Promise<{ deleted: boolean; sample_id: string; remaining_count: number }> {
  return requestJson<{ deleted: boolean; sample_id: string; remaining_count: number }>(
    `/api/voices/${encodeURIComponent(voiceId)}/samples/${encodeURIComponent(sampleId)}`,
    {
      method: "DELETE",
      tenantId,
    },
  );
}

export function getCorpusManifestUrl(voiceId: string): string {
  return resolveBlobUrl(`/api/voices/${encodeURIComponent(voiceId)}/corpus-manifest`);
}

export function createLongAudioImport(
  tenantId: string,
  voiceId: string,
  payload: {
    mediaFile: File;
    asrProvider?: AsrProviderName;
    enableDiarization?: boolean;
    minClipSec?: number;
    maxClipSec?: number;
  },
): Promise<LongAudioImportCreateResponse> {
  const form = new FormData();
  form.append("media_file", payload.mediaFile, payload.mediaFile.name);
  if (payload.asrProvider) {
    form.append("asr_provider", payload.asrProvider);
  }
  if (payload.enableDiarization !== undefined) {
    form.append(
      "enable_diarization",
      payload.enableDiarization ? "true" : "false",
    );
  }
  if (payload.minClipSec !== undefined) {
    form.append("min_clip_sec", String(payload.minClipSec));
  }
  if (payload.maxClipSec !== undefined) {
    form.append("max_clip_sec", String(payload.maxClipSec));
  }
  return requestJson<LongAudioImportCreateResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/long-audio-imports`,
    {
      method: "POST",
      tenantId,
      formData: form,
    },
  );
}

export async function listLongAudioImports(
  tenantId: string,
  voiceId: string,
): Promise<LongAudioImport[]> {
  const res = await requestJson<LongAudioImportListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/long-audio-imports`,
    { tenantId },
  );
  return res.imports;
}

export function patchVoiceSample(
  tenantId: string,
  voiceId: string,
  sampleId: string,
  payload: {
    transcript?: string;
    review_status?: ReviewStatus;
  },
): Promise<{ sample: VoiceSampleRecord }> {
  return requestJson<{ sample: VoiceSampleRecord }>(
    `/api/voices/${encodeURIComponent(voiceId)}/samples/${encodeURIComponent(sampleId)}`,
    {
      method: "PATCH",
      tenantId,
      body: payload,
    },
  );
}

export function bulkReviewVoiceSamples(
  tenantId: string,
  voiceId: string,
  payload: BulkReviewRequest,
): Promise<BulkReviewResponse> {
  return requestJson<BulkReviewResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/samples/bulk-review`,
    {
      method: "POST",
      tenantId,
      body: payload,
    },
  );
}

export function createCorpusSnapshot(
  tenantId: string,
  voiceId: string,
  payload?: {
    include_prompt_bank?: boolean;
    val_split_ratio?: number;
  },
): Promise<CreateCorpusSnapshotResponse> {
  return requestJson<CreateCorpusSnapshotResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/corpus-snapshots`,
    {
      method: "POST",
      tenantId,
      body: payload ?? {},
    },
  );
}

export async function listCorpusSnapshots(
  tenantId: string,
  voiceId: string,
): Promise<CorpusSnapshot[]> {
  const res = await requestJson<CorpusSnapshotListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/corpus-snapshots`,
    { tenantId },
  );
  return res.snapshots;
}

export function getTrainingJobEventsUrl(jobId: string): string {
  return resolveBlobUrl(`/api/jobs/${encodeURIComponent(jobId)}/events`);
}

export function getJobEventsUrl(jobId: string): string {
  return getTrainingJobEventsUrl(jobId);
}

export function startTrainingJob(
  tenantId: string,
  voiceId: string,
  body: {
    snapshot_id: string;
    engine: TrainingEngine;
    provider: TrainingProviderName;
    allow_evict_pinned: boolean;
    hyperparams?: TrainingHyperparams;
  },
): Promise<TrainingJobStartResponse> {
  return requestJson<TrainingJobStartResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/training-jobs`,
    {
      method: "POST",
      tenantId,
      body,
    },
  );
}

export async function listTrainingJobs(
  tenantId: string,
  voiceId: string,
): Promise<TrainingJobRecord[]> {
  const res = await requestJson<TrainingJobListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/training-jobs`,
    { tenantId },
  );
  return res.jobs;
}

export function cancelTrainingJob(
  tenantId: string,
  voiceId: string,
  jobId: string,
): Promise<{ job_id: string; status: string }> {
  return requestJson<{ job_id: string; status: string }>(
    `/api/voices/${encodeURIComponent(voiceId)}/training-jobs/${encodeURIComponent(jobId)}/cancel`,
    {
      method: "POST",
      tenantId,
    },
  );
}

export function listVoiceCheckpoints(
  tenantId: string,
  voiceId: string,
): Promise<VoiceCheckpointListResponse> {
  return requestJson<VoiceCheckpointListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/checkpoints`,
    { tenantId },
  );
}

export function activateVoiceCheckpoint(
  tenantId: string,
  voiceId: string,
  checkpointId: string,
): Promise<{ checkpoint: VoiceCheckpoint; voice: VoiceProfile }> {
  return requestJson<{ checkpoint: VoiceCheckpoint; voice: VoiceProfile }>(
    `/api/voices/${encodeURIComponent(voiceId)}/checkpoints/${encodeURIComponent(checkpointId)}/activate`,
    {
      method: "POST",
      tenantId,
    },
  );
}

export function deleteVoiceCheckpoint(
  tenantId: string,
  voiceId: string,
  checkpointId: string,
): Promise<{ deleted: boolean; checkpoint_id: string }> {
  return requestJson<{ deleted: boolean; checkpoint_id: string }>(
    `/api/voices/${encodeURIComponent(voiceId)}/checkpoints/${encodeURIComponent(checkpointId)}`,
    {
      method: "DELETE",
      tenantId,
    },
  );
}

export function createSingingCover(
  tenantId: string,
  voiceId: string,
  formData: FormData,
): Promise<SingingCoverStartResponse> {
  return requestJson<SingingCoverStartResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/singing-covers`,
    {
      method: "POST",
      tenantId,
      formData,
    },
  );
}

export function listSingingCovers(
  tenantId: string,
  voiceId: string,
): Promise<SingingCoverListResponse> {
  return requestJson<SingingCoverListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/singing-covers`,
    { tenantId },
  );
}

export function getSingingJob(
  tenantId: string,
  singingJobId: string,
): Promise<SingingJobRecord> {
  return requestJson<SingingJobRecord>(
    `/api/singing-jobs/${encodeURIComponent(singingJobId)}`,
    { tenantId },
  );
}

export function createSongGeneration(
  tenantId: string,
  voiceId: string,
  payload: SongGenerationRequest,
): Promise<SongGenerationStartResponse> {
  return requestJson<SongGenerationStartResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/song-generations`,
    {
      method: "POST",
      tenantId,
      body: payload,
    },
  );
}

export function listSongGenerations(
  tenantId: string,
  voiceId: string,
): Promise<SongGenerationListResponse> {
  return requestJson<SongGenerationListResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/song-generations`,
    { tenantId },
  );
}

export function createMeeting(
  tenantId: string,
  payload: import("./types").MeetingCreateRequest,
): Promise<import("./types").MeetingRecord> {
  return requestJson<import("./types").MeetingRecord>("/api/meetings", {
    method: "POST",
    tenantId,
    body: payload,
  });
}

export async function listMeetings(
  tenantId: string,
): Promise<import("./types").MeetingRecord[]> {
  const res = await requestJson<
    import("./types").MeetingListResponse | import("./types").MeetingRecord[]
  >("/api/meetings", { tenantId });
  return Array.isArray(res) ? res : (res.meetings ?? []);
}

export function getMeeting(
  tenantId: string,
  meetingId: string,
): Promise<import("./types").MeetingDetailResponse> {
  return requestJson<import("./types").MeetingDetailResponse>(
    `/api/meetings/${encodeURIComponent(meetingId)}`,
    { tenantId },
  );
}

export function stopMeeting(
  tenantId: string,
  meetingId: string,
): Promise<import("./types").MeetingRecord> {
  return requestJson<import("./types").MeetingRecord>(
    `/api/meetings/${encodeURIComponent(meetingId)}/stop`,
    { method: "POST", tenantId },
  );
}

export function deleteMeeting(
  tenantId: string,
  meetingId: string,
): Promise<{ deleted: boolean; meeting_id: string }> {
  return requestJson<{ deleted: boolean; meeting_id: string }>(
    `/api/meetings/${encodeURIComponent(meetingId)}`,
    { method: "DELETE", tenantId },
  );
}

export function triggerMeetingAgent(
  tenantId: string,
  meetingId: string,
): Promise<{ triggered: boolean; queued_utterances?: number }> {
  return requestJson<{ triggered: boolean; queued_utterances?: number }>(
    `/api/meetings/${encodeURIComponent(meetingId)}/agent/trigger`,
    { method: "POST", tenantId },
  );
}

export function abortMeetingAgent(
  tenantId: string,
  meetingId: string,
): Promise<{ aborted: boolean }> {
  return requestJson<{ aborted: boolean }>(
    `/api/meetings/${encodeURIComponent(meetingId)}/agent/abort`,
    { method: "POST", tenantId },
  );
}

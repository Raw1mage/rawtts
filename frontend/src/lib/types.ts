export type LanguageTag = "zh-TW" | "en-US" | "zh-TW-en-mix";

export type VoiceStatus =
  | "DRAFT"
  | "PREVIEW_READY"
  | "TRAINING"
  | "EVALUATING"
  | "PUBLISHED"
  | "ARCHIVED";

export type InviteStatus = "ACTIVE" | "SUBMITTED" | "EXPIRED" | "REVOKED";

export type ProviderName =
  | "mock"
  | "http-worker"
  | "dginfra-batch"
  | "vgpumcp-slot";

export type JobStatus =
  | "queued"
  | "running"
  | "ok"
  | "failed"
  | "not-run"
  | "empty"
  | "indeterminate";

export type JobKind = "single" | "deck_batch" | "lora_train";

export interface AudioMetrics {
  duration_sec: number;
  sample_rate: number;
  snr_db: number;
  lufs: number;
  peak_dbfs: number;
}

export interface VoiceProfile {
  voice_id: string;
  tenant_id: string;
  display_name: string;
  language_tags: LanguageTag[];
  style_tags: string[];
  status: VoiceStatus;
  release_version: number;
  ref_audio_key: string | null;
  ref_transcript: string | null;
  consent_audio_key: string | null;
  consent_verified_at: string | null;
  audio_metrics: AudioMetrics | null;
  default_speed: number;
  pronunciation_dict: Record<string, string>;
  phase2_lora_artifact_key: string | null;
  phase2_training_job_id: string | null;
  phase3_singing_artifact_key: string | null;
  created_at: string;
  updated_at: string;
}

export interface HealthResponse {
  status: string;
  storage: string;
  default_provider: ProviderName;
  provider_health: {
    provider: ProviderName;
    ready: boolean;
    detail: string;
    default_engine?: string;
    available_engines?: string[];
    engine?: string;
  };
}

export interface InviteCreateResponse {
  invite_id: string;
  voice_id: string;
  invite_token: string;
  consent_phrase: string;
  consent_code: string;
  prompt_script: string[];
  expires_at: string;
  status: InviteStatus;
}

export interface InvitePublicInfo {
  invite_id: string;
  voice_id: string;
  display_name: string;
  consent_phrase: string;
  consent_code: string;
  prompt_script: string[];
  expires_at: string;
  status: InviteStatus;
}

export interface InviteUploadResponse {
  outcome: string;
  voice: VoiceProfile;
  metrics: AudioMetrics;
  preview_url: string;
}

export interface PublishVoiceResponse {
  voice: VoiceProfile;
  release_version: number;
  ref_audio_url: string;
  manifest_key: string;
}

export interface SynthesisSingleResponse {
  job_id: string;
  status: JobStatus;
  outcome: string;
  provider: ProviderName;
  voice_id: string;
  audio_url: string;
  duration_sec: number;
  sample_rate: number;
  sha256: string;
}

export interface SynthesisJobItem {
  item_id: string;
  audio_url: string;
  srt_url: string | null;
  duration_sec: number;
  sample_rate: number;
  sha256: string;
}

export interface SynthesisDeckResponse {
  job_id: string;
  status: JobStatus;
  outcome: string;
  provider: ProviderName;
  voice_id: string;
  archive_url: string | null;
  total_duration_sec: number;
  slide_count: number;
  items: SynthesisJobItem[];
}

export interface JobProgressEvent {
  job_id: string;
  voice_id: string;
  kind: JobKind;
  status: JobStatus;
  progress_seq: number;
  completed_items: number;
  total_items: number;
}

export interface ApiErrorPayload {
  error_code?: string;
  message?: string;
  detail?: string;
}

export interface PromptSetItem {
  prompt_id: string;
  order: number;
  title: string;
  style_tag: string;
  style_label: string;
  phonetic_focus: string;
  target_duration_sec: [number, number];
  script: string;
}

export interface PromptSetResponse {
  version: string;
  prompts: PromptSetItem[];
}

export interface VoiceSampleRecord {
  sample_id: string;
  voice_id: string;
  prompt_id: string;
  style_tag: string;
  title: string;
  transcript: string;
  audio_url: string;
  duration_sec: number;
  sample_rate: number;
  snr_db: number;
  lufs: number;
  peak_dbfs: number;
  is_primary: boolean;
  created_at: string;
}

export interface VoiceSampleListResponse {
  voice_id: string;
  prompt_set_version: string;
  total_prompts: number;
  completed_prompts: number;
  total_duration_sec: number;
  samples: VoiceSampleRecord[];
}

export interface UploadPromptSampleResponse {
  sample: VoiceSampleRecord;
  voice: VoiceProfile;
  completed_prompts: number;
  total_prompts: number;
}

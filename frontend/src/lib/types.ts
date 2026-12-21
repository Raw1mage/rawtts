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

export type JobKind = "single" | "deck_batch" | "lora_train" | "corpus_prep";

export type ReviewStatus =
  | "auto_approved"
  | "needs_review"
  | "approved"
  | "rejected";

export type AsrProviderName = "faster-whisper" | "whisperx" | "mock";

export type TrainingEngine = "voxcpm2" | "voxcpm1.5";

export type SynthesisEngine = "cosyvoice2" | "fish-speech" | "voxcpm2" | "voxcpm1.5";

export type TrainingProviderName = "http-worker" | "dginfra-batch" | "mock";

export type SingingPitchMode = "auto" | "manual";

export type SingingJobMode = "cover" | "voice_cloned" | "base_only";

export type SingingProviderName = "http-worker" | "mock";

export type SongGenerationMode = "voice_cloned" | "base_only";

export type SongComposerTier = "2b-turbo" | "xl-4b";

export type SongLanguage = "zh-TW" | "zh" | "en" | "zh-en";

export type SongComposerProviderName = "http-worker" | "dginfra-batch" | "mock";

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
  transcript_auto_generated?: boolean;
}

export interface VoiceTranscribePreviewResponse {
  outcome: "ok" | "empty";
  transcript: string;
  provider: string;
  duration_ms: number;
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
  checkpoint_id?: string | null;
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
  stage?: string | null;
  step?: number;
  total_steps?: number;
  epoch?: number;
  loss?: number | null;
  val_loss?: number | null;
  vram_peak_mb?: number | null;
  checkpoint_id?: string | null;
  error_code?: string | null;
  error_message?: string | null;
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
  source_import_id?: string | null;
  review_status?: ReviewStatus;
  asr_confidence?: number | null;
  start_ms?: number | null;
  end_ms?: number | null;
  speaker_label?: string | null;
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

export interface LongAudioImport {
  import_id: string;
  tenant_id: string;
  voice_id: string;
  job_id: string;
  filename: string;
  mime_type: string;
  raw_blob_key: string;
  master_wav_key: string | null;
  duration_sec: number | null;
  total_clips: number;
  approved_clips: number;
  rejected_clips: number;
  status: JobStatus;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface LongAudioImportCreateResponse {
  import_id: string;
  job_id: string;
  status: JobStatus;
  progress_seq: number;
}

export interface LongAudioImportListResponse {
  imports: LongAudioImport[];
}

export interface BulkReviewRequest {
  sample_ids?: string[];
  source_import_id?: string;
  min_snr_db?: number;
  min_asr_confidence?: number;
  target_status: "approved" | "rejected";
}

export interface BulkReviewResponse {
  updated_count: number;
}

export interface CorpusSnapshotExporters {
  voxcpm_train_jsonl: string;
  voxcpm_val_jsonl?: string | null;
  cosyvoice_kaldi_prefix: string;
  gptsovits_list: string;
}

export interface CorpusSnapshot {
  snapshot_id: string;
  tenant_id: string;
  voice_id: string;
  schema_version: string;
  clip_count: number;
  total_duration_sec: number;
  manifest_blob_key: string;
  manifest_sha256: string;
  exporters: CorpusSnapshotExporters;
  signed_urls?: Record<string, string | null | undefined>;
  status: "READY" | "ARCHIVED";
  created_at: string;
}

export interface CreateCorpusSnapshotResponse {
  snapshot: CorpusSnapshot;
  signed_urls: Record<string, string | null | undefined>;
}

export interface CorpusSnapshotListResponse {
  snapshots: CorpusSnapshot[];
}

export interface TrainingHyperparams {
  lora_rank?: number;
  max_steps?: number;
  learning_rate?: number;
  batch_size?: number;
  max_duration_secs?: number;
}

export interface TrainingJobRecord {
  job_id: string;
  voice_id: string;
  snapshot_id: string;
  engine: TrainingEngine;
  provider: TrainingProviderName;
  status: JobStatus | "cancelled" | "completed";
  stage: string | null;
  step: number;
  total_steps: number;
  epoch: number;
  loss: number | null;
  val_loss: number | null;
  vram_peak_mb: number | null;
  progress_seq: number;
  error_code: string | null;
  error_message: string | null;
  checkpoint_id: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}

export interface TrainingJobStartResponse {
  job_id: string;
  voice_id: string;
  provider: TrainingProviderName;
  engine: TrainingEngine;
  status: JobStatus;
  progress_seq: number;
}

export interface TrainingJobListResponse {
  voice_id: string;
  outcome: string;
  jobs: TrainingJobRecord[];
}

export interface VoiceCheckpointMetrics {
  final_loss?: number | null;
  val_loss?: number | null;
  steps?: number;
  lora_r?: number;
  lora_alpha?: number;
  train_duration_sec?: number;
  vram_peak_mb?: number | null;
}

export interface VoiceCheckpoint {
  checkpoint_id: string;
  tenant_id: string;
  voice_id: string;
  job_id: string;
  snapshot_id: string;
  engine: TrainingEngine;
  base_model_id: string;
  artifact_key: string;
  artifact_sha256: string;
  artifact_size_bytes: number;
  metrics: VoiceCheckpointMetrics;
  is_active: boolean;
  created_at: string;
}

export interface VoiceCheckpointListResponse {
  voice_id: string;
  outcome: string;
  active_checkpoint_id: string | null;
  checkpoints: VoiceCheckpoint[];
}

export interface SingingJobRecord {
  singing_job_id: string;
  job_id: string;
  voice_id: string;
  kind: string;
  mode: SingingJobMode;
  provider: "http-worker" | "dginfra-batch" | "mock";
  stage: string | null;
  status: JobStatus;
  progress_seq: number;
  pitch_shift_applied: number | null;
  error_code: string | null;
  error_message: string | null;
  mix_url: string | null;
  vocals_url: string | null;
  instrumental_url: string | null;
  base_song_url: string | null;
  sha256: string | null;
  sample_rate: number | null;
  duration_sec: number | null;
  lyrics?: string | null;
  style_prompt?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SingingCoverStartResponse {
  singing_job_id: string;
  job_id: string;
  voice_id: string;
  mode: SingingJobMode;
  stage: string | null;
  status: JobStatus;
  progress_seq: number;
}

export interface SingingCoverListResponse {
  voice_id: string;
  outcome: string;
  jobs: SingingJobRecord[];
}

export interface SongGenerationRequest {
  lyrics: string;
  style_prompt: string;
  language?: SongLanguage;
  duration_sec?: number;
  mode?: SongGenerationMode;
  composer_tier?: SongComposerTier;
  sample_id?: string | null;
  checkpoint_id?: string | null;
  pitch_shift_mode?: SingingPitchMode;
  semi_tone_shift?: number;
  vocal_gain_db?: number;
  instrumental_gain_db?: number;
  seed?: number | null;
  provider?: SongComposerProviderName | null;
}

export interface SongGenerationStartResponse {
  singing_job_id: string;
  job_id: string;
  voice_id: string;
  mode: SingingJobMode;
  stage: string | null;
  status: JobStatus;
  progress_seq: number;
}

export interface SongGenerationListResponse {
  voice_id: string;
  outcome: string;
  jobs: SingingJobRecord[];
}

export type MeetingSourceMode = "mic" | "mic_and_tab";

export type MeetingAsrProvider =
  | "mock"
  | "vertex-stt-v2"
  | "gemini-live"
  | "openai-realtime";

export type MeetingAgentProvider = "mock" | "cmsgw";

export type MeetingStatus =
  | "created"
  | "recording"
  | "paused"
  | "finalizing"
  | "completed"
  | "failed";

export interface MeetingCreateRequest {
  title: string;
  source_mode: MeetingSourceMode;
  asr_provider?: MeetingAsrProvider;
  agent_provider?: MeetingAgentProvider;
  language_hints?: string[];
  diarization_enabled?: boolean;
  max_speakers?: number;
}

export interface MeetingRecord {
  meeting_id: string;
  tenant_id: string;
  title: string;
  status: MeetingStatus;
  source_mode: MeetingSourceMode;
  asr_provider: MeetingAsrProvider;
  agent_provider: MeetingAgentProvider;
  cmsgw_session_id?: string | null;
  audio_blob_key?: string | null;
  audio_download_url?: string | null;
  audio_sha256?: string | null;
  duration_ms: number;
  deck_revision: number;
  error_code?: string | null;
  error_message?: string | null;
  created_at: string;
  updated_at: string;
  ended_at?: string | null;
}

export interface MeetingTranscriptUtterance {
  event_seq?: number;
  meeting_id: string;
  utterance_id: string;
  speaker_label: string;
  start_ms: number;
  end_ms: number;
  is_final: boolean;
  text: string;
  confidence: number;
  emitted_at?: string;
}

export type SlideLayoutHint =
  | "title"
  | "agenda"
  | "two_column"
  | "diagram"
  | "metrics"
  | "table"
  | "timeline"
  | "summary";

export interface SlideRecord {
  meeting_id: string;
  slide_id: string;
  order_index: number;
  title: string;
  body_html: string;
  speaker_notes: string;
  layout_hint: SlideLayoutHint | string;
  source_utterance_ids: string[];
  revision: number;
  updated_at: string;
}

export interface MeetingDetailResponse {
  meeting: MeetingRecord;
  utterances: MeetingTranscriptUtterance[];
  slides: SlideRecord[];
}

export interface MeetingListResponse {
  meetings: MeetingRecord[];
}


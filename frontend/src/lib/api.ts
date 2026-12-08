import type {
  HealthResponse,
  InviteCreateResponse,
  InvitePublicInfo,
  InviteUploadResponse,
  LanguageTag,
  ProviderName,
  PublishVoiceResponse,
  SynthesisDeckResponse,
  SynthesisSingleResponse,
  VoiceProfile,
  VoiceStatus,
} from "./types";

const TOKEN_STORAGE_KEY = "rawtts_api_token_v1";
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

export function loadStoredToken(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveStoredToken(token: string): void {
  if (typeof window === "undefined") return;
  try {
    if (token.trim()) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in restricted contexts
  }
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

async function requestJson<T>(
  path: string,
  options: {
    method?: string;
    token?: string;
    tenantId?: string;
    body?: unknown;
    formData?: FormData;
  } = {},
): Promise<T> {
  const apiBase = getApiBase();
  const url = `${apiBase}${path.startsWith("/") ? path : `/${path}`}`;
  const headers: Record<string, string> = {};
  if (options.token) {
    headers["Authorization"] = `Bearer ${options.token}`;
  }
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
    const errMsg =
      typeof parsed.message === "string"
        ? parsed.message
        : typeof parsed.detail === "string"
          ? parsed.detail
          : `Request failed with HTTP ${res.status}`;
    throw new ApiError(res.status, errCode, errMsg);
  }

  return parsed as T;
}

export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/health");
}

export async function listVoices(
  token: string,
  tenantId: string,
  status?: VoiceStatus | "",
): Promise<VoiceProfile[]> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const data = await requestJson<{ voices: VoiceProfile[] }>(
    `/api/voices${qs}`,
    { token, tenantId },
  );
  return data.voices;
}

export function createVoice(
  token: string,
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
    token,
    tenantId,
    body: payload,
  });
}

export function updateVoiceDictionary(
  token: string,
  tenantId: string,
  voiceId: string,
  pronunciationDict: Record<string, string>,
  replace = true,
): Promise<VoiceProfile> {
  return requestJson<VoiceProfile>(
    `/api/voices/${encodeURIComponent(voiceId)}/dictionary`,
    {
      method: "PATCH",
      token,
      tenantId,
      body: { pronunciation_dict: pronunciationDict, replace },
    },
  );
}

export function createVoiceInvite(
  token: string,
  tenantId: string,
  voiceId: string,
  payload: { ttl_hours?: number; prompt_script?: string[] | null } = {},
): Promise<InviteCreateResponse> {
  return requestJson<InviteCreateResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/invites`,
    {
      method: "POST",
      token,
      tenantId,
      body: payload,
    },
  );
}

export function publishVoice(
  token: string,
  tenantId: string,
  voiceId: string,
  payload: { ref_transcript?: string | null; default_speed?: number | null } = {},
): Promise<PublishVoiceResponse> {
  return requestJson<PublishVoiceResponse>(
    `/api/voices/${encodeURIComponent(voiceId)}/publish`,
    {
      method: "POST",
      token,
      tenantId,
      body: payload,
    },
  );
}

export function archiveVoice(
  token: string,
  tenantId: string,
  voiceId: string,
): Promise<VoiceProfile> {
  return requestJson<VoiceProfile>(
    `/api/voices/${encodeURIComponent(voiceId)}/archive`,
    {
      method: "POST",
      token,
      tenantId,
    },
  );
}

export function synthesizeSingle(
  token: string,
  tenantId: string,
  payload: {
    voice_id: string;
    text: string;
    speed?: number;
    provider?: ProviderName;
    dict_overrides?: Record<string, string>;
    preview?: boolean;
  },
): Promise<SynthesisSingleResponse> {
  const path = payload.preview ? "/api/synthesize/preview" : "/api/synthesize";
  return requestJson<SynthesisSingleResponse>(path, {
    method: "POST",
    token,
    tenantId,
    body: {
      voice_id: payload.voice_id,
      text: payload.text,
      speed: payload.speed,
      provider: payload.provider,
      dict_overrides: payload.dict_overrides,
    },
  });
}

export function synthesizeDeck(
  token: string,
  tenantId: string,
  payload: {
    voice_id: string;
    slides: Array<{ slide_id: string; text: string; notes?: string }>;
    speed?: number;
    provider?: ProviderName;
    dict_overrides?: Record<string, string>;
  },
): Promise<SynthesisDeckResponse> {
  return requestJson<SynthesisDeckResponse>("/api/synthesize/deck", {
    method: "POST",
    token,
    tenantId,
    body: payload,
  });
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
    consentAudio: Blob;
    refTranscript: string;
    consentCode?: string;
  },
): Promise<InviteUploadResponse> {
  const form = new FormData();
  form.append("reference_audio", payload.referenceAudio, "reference.wav");
  form.append("consent_audio", payload.consentAudio, "consent.wav");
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

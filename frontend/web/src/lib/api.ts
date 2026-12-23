/**
 * MONTA — API client
 *
 * One place that knows the backend contract. Every call surfaces a typed
 * `ApiError` carrying the HTTP status, the backend's message and the
 * `X-Request-ID`, so the UI can show something specific and a support request
 * can be traced end to end.
 *
 * Uploads use XMLHttpRequest rather than fetch because only XHR reports real
 * byte-level progress; the progress bars are measured, never animated.
 */

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? 'http://localhost:8000/api/v1';
const USER_HEADER = 'X-MONTA-User';
const USER_ID = process.env.NEXT_PUBLIC_MONTA_USER ?? 'local';
const ACCESS_TOKEN_KEY = 'monta.access_token';
const REFRESH_TOKEN_KEY = 'monta.refresh_token';

export function getAccessToken(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage.getItem(ACCESS_TOKEN_KEY);
  } catch {
    return null;
  }
}

export function getRefreshToken(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage.getItem(REFRESH_TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setAuthTokens(accessToken: string, refreshToken?: string | null): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
    if (refreshToken !== undefined) {
      if (refreshToken) {
        window.localStorage.setItem(REFRESH_TOKEN_KEY, refreshToken);
      } else {
        window.localStorage.removeItem(REFRESH_TOKEN_KEY);
      }
    }
  } catch {
    // Ignore storage errors (e.g. private browsing / quota exceeded)
  }
}

export function clearAuthTokens(): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.removeItem(ACCESS_TOKEN_KEY);
    window.localStorage.removeItem(REFRESH_TOKEN_KEY);
  } catch {
    // Ignore storage errors
  }
}

export interface AuthTokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  role: string;
  scopes: string[];
}

export interface RevokeTokenResponse {
  revoked: boolean;
  revoked_jtis: string[];
}

export interface VoiceoverRequest {
  project_id: string;
  text: string;
  voice?: string;
  language?: string;
}

export interface VoiceoverResponse {
  status: string;
  text: string;
  voice: string;
  language: string;
  audio_path: string;
  download_url?: string;
}

export interface DjRemixRequest {
  project_id: string;
  prompt?: string;
  mood?: string;
  style?: string;
  duration_s?: number;
  track_url?: string;
}

export interface DjRemixResponse {
  status: string;
  project_id: string;
  original_bpm?: number;
  target_bpm?: number;
  remixed_path?: string;
  download_url?: string;
}

export interface MashupRequest {
  project_id: string;
  prompt?: string;
  mood?: string;
  style?: string;
  duration_s?: number;
  track_url?: string;
  secondary_url?: string;
}

export interface MashupResponse {
  status: string;
  project_id: string;
  mashup_path?: string;
  download_url?: string;
}

export interface ExtendBeatRequest {
  project_id: string;
  duration_s: number;
  track_url?: string;
  mood?: string;
  style?: string;
  prompt?: string;
}

export interface ExtendBeatResponse {
  status: string;
  project_id: string;
  duration_s?: number;
  track_path?: string;
  extended_path?: string;
  download_url?: string;
}

export interface ReviewFeedbackRequest {
  project_id: string;
  edit_id: string;
  narrative_quality: number;
  pacing: number;
  shot_relevance: number;
  audio_sync: number;
  overall: number;
  notes?: string;
  liked?: boolean;
  tags?: string[];
  style?: string;
  prompt_summary?: string;
  story_pattern?: string | null;
}

export interface ReviewFeedbackResponse {
  status: string;
  dedup_key?: string;
  timestamp?: string;
}

export type ProjectStatus =
  | 'draft' | 'uploading' | 'queued' | 'analyzing' | 'story_building' | 'rendering' | 'complete' | 'failed';
export type ClipStatus = 'uploaded' | 'analyzing' | 'analyzed' | 'rejected' | 'failed';
export type Stage = 'uploaded' | 'validating' | 'analyzing' | 'story_building' | 'timeline_building' | 'rendering' | 'complete' | 'failed';

export interface ValidationIssue {
  code: string;
  message: string;
  detail?: Record<string, unknown>;
}

export interface Clip {
  id: string;
  status: ClipStatus;
  filename: string;
  original_filename: string;
  format: string;
  duration: number | null;
  fps: number | null;
  resolution: string | null;
  resolution_class: string | null;
  video_codec: string | null;
  bitrate: number | null;
  file_size_bytes: number;
  has_audio: boolean;
  audio_streams: Array<Record<string, unknown>> | null;
  sha256: string;
  duplicate_of: string | null;
  rejection_issues: ValidationIssue[] | null;
  created_at: string | null;
  preview_url?: string | null;
}

export interface Job {
  id: string;
  kind: string;
  state: 'pending' | 'queued' | 'running' | 'succeeded' | 'failed' | 'submit_failed' | 'cancelled';
  stage: string | null;
  task_id: string | null;
  attempts: number;
  error: string | null;
  prompt_version: number | null;
  prompt_snapshot: string | null;
  target_platform_snapshot: string | null;
  edit_options_snapshot: EditOptions | null;
  retry_of_job_id: string | null;
  revision_mode: string | null;
  inherited_requirements: string[];
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface QuotaClass {
  resolution_class: string;
  clips_used: number;
  max_clips: number;
  seconds_used: number;
  max_seconds: number;
}

export interface Project {
  id: string;
  title: string;
  description: string | null;
  status: ProjectStatus;
  status_detail: string | null;
  raw_prompt: string | null;
  target_platform: string;
  edit_options: EditOptions;
  prompt_version: number;
  created_at: string | null;
  updated_at: string | null;
  clip_count: number;
}

export interface ProjectDetail extends Project {
  manual_draft: ManualTimeline | null;
  manual_draft_prompt_version: number | null;
  manual_draft_revision: number;
  clips: Clip[];
  jobs: Job[];
  quota: QuotaClass[];
  total_duration_s: number;
  story_pattern: string | null;
  story_duration_s: number | null;
  story_cuts: number | null;
  story_score: number | null;
  render_status: string | null;
  render_url: string | null;
  render_resolution: string | null;
  render_duration_s: number | null;
  render_size_bytes: number | null;
  renders: Render[];
}

export interface EditOptions {
  target_duration_s: number | null;
  color_grade: string | null;
  caption_style: string | null;
  music_style: string | null;
  add_music: boolean | null;
  aspect_ratio?: string | null;
  style_preset?: string | null;
  pace?: string | null;
  transition?: string | null;
  transition_duration_ms?: number | null;
  scale_mode?: 'fit' | 'fill' | 'stretch' | null;
  brightness?: number | null;
  contrast?: number | null;
  saturation?: number | null;
  gamma?: number | null;
  shadow_coolness?: number | null;
  highlight_warmth?: number | null;
  vignette?: number | null;
  title_position?: 'center' | 'lower_third' | null;
  include_prior_exports?: boolean;
  manual_timeline?: ManualTimeline | null;
}

export interface ManualShot {
  clip_id: string;
  source_in_ms: number;
  source_out_ms: number;
  transition_in: string;
  transition_in_ms: number;
  volume: number;
  fade_in_ms?: number;
  fade_out_ms?: number;
  color?: { brightness?: number; contrast?: number; saturation?: number; gamma?: number;
    shadow_coolness?: number; highlight_warmth?: number; vignette?: number } | null;
}

export interface ManualTimeline {
  shots: ManualShot[];
  music_volume?: number | null;
  music_ducking?: boolean | null;
  captions?: Array<{ start: number; end: number; text: string }> | null;
  titles?: Array<{ overlay_index: number; text: string; start_s: number; end_s: number;
    position: 'center' | 'below_title' | 'top' | 'lower_third' | 'bottom' }> | null;
}

export interface TimelineArtifact {
  project_id: string;
  timeline: {
    width: number;
    height: number;
    fps: number;
    total_duration_ms: number;
    video_segments: Array<{
      segment_id: string;
      clip_id: string;
      source_in_ms: number;
      source_out_ms: number;
      timeline_start_ms: number;
      timeline_end_ms: number;
      transition_in: string;
      transition_in_ms: number;
      volume: number;
      fade_in_ms: number;
      fade_out_ms: number;
      color?: ManualShot['color'];
      emotional_stage?: string | null;
      narrative_role?: string | null;
      act_id?: string | null;
      is_hero: boolean;
    }>;
    audio_segments: Array<{
      track_id: string;
      timeline_start_ms: number;
      timeline_end_ms: number;
      volume: number;
      ducking: boolean;
    }>;
    text_overlays?: Array<{
      overlay_id: string;
      role: string;
      text: string;
      start_ms: number;
      end_ms: number;
      position: 'center' | 'below_title' | 'top' | 'lower_third' | 'bottom';
    }>;
  };
  trace: {
    job_id?: string;
    prompt_version?: number;
    edit_options?: EditOptions;
    caption_state?: string;
    caption_error?: string;
    caption_segments?: Array<{ start: number; end: number; text: string }>;
    creative_brief?: {
      directives?: Array<{
        category: string;
        priority: 'required' | 'preferred' | 'optional';
        value: string;
        source_span: string;
        origin: 'prompt' | 'explicit_setting';
      }>;
    };
    shot_decisions?: Array<{
      clip_id: string; reason: string; origin: 'ai_inference' | 'user_override';
      frame_evidence?: { time_s: number; description: string; model_id: string; status: 'model_observation_unverified' } | null;
    }>;
    manual_timeline_applied?: boolean;
    story_validation?: { passed: boolean; violations: Array<{
      rule: string; severity: 'error' | 'warning'; message: string;
    }> };
    unsupported_effects?: Array<{ effect: string; status: string; reason: string; evidence?: string[] }>;
    render_quality?: {
      status: 'passed' | 'warning' | 'failed' | 'unavailable';
      checks: Array<{ name: string; status: string; detail: string; evidence: Record<string, unknown> }>;
    };
    timeline_validation?: { is_valid: boolean; errors: string[]; warnings: string[] };
    speech_alignment?: { status: 'unavailable' | 'blocked' | 'partial' | 'aligned' | 'user_override' | 'verified'; reason: string };
  };
}

export interface Render {
  id: string;
  job_id: string | null;
  is_current?: boolean;
  requires_review?: boolean;
  promotion_available?: boolean;
  status: string;
  resolution: string;
  format: string;
  platform: string | null;
  duration: number | null;
  file_size_bytes: number | null;
  created_at: string | null;
  preview_url: string | null;
}

export interface UploadFileResult {
  filename: string;
  accepted: boolean;
  clip: Clip | null;
  issues: ValidationIssue[] | null;
  duplicate_of: string | null;
}

export interface UploadResponse {
  project_id: string;
  accepted: number;
  rejected: number;
  results: UploadFileResult[];
  project_status: ProjectStatus;
}

export interface UploadLimits {
  allowed_extensions: string[];
  max_file_bytes: number;
  max_request_bytes: number;
  max_files_per_request: number;
  max_clip_seconds: number;
  min_clip_seconds: number;
  resolution_classes: Array<{ name: string; max_pixels: number; max_clips: number; max_total_seconds: number }>;
}

export interface JobSubmission {
  tracking_id: string;
  job_id: string;
  task_id: string | null;
  state: Job['state'];
  project_status: ProjectStatus;
}

export interface ProgressEvent {
  type?: string;
  project_id: string;
  stage: Stage;
  message: string;
  job_id?: string | null;
  clip_id?: string | null;
  percent?: number | null;
  detail?: Record<string, unknown>;
  at: string;
}

export interface Health {
  status: 'ok' | 'degraded';
  database: boolean;
  queue: boolean;
  storage: boolean;
  ffprobe: boolean;
  ollama_available: boolean;
  local_ai_ready: boolean;
  ollama_models: string[];
  detail: Record<string, string>;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly requestId: string | null = null,
    readonly body: unknown = null,
  ) {
    super(message);
    this.name = 'ApiError';
  }

  /** True when the backend itself could not be reached (server down, DNS, CORS, offline). */
  get isNetwork(): boolean {
    return this.status === 0;
  }
}

let refreshInFlight: Promise<AuthTokenResponse> | null = null;

async function request<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const accessToken = getAccessToken();
  const headers = new Headers({
    Accept: 'application/json',
    [USER_HEADER]: USER_ID,
    ...(init.body ? { 'Content-Type': 'application/json' } : {}),
  });
  if (accessToken && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${accessToken}`);
  }
  if (init.headers) {
    new Headers(init.headers).forEach((value, key) => {
      headers.set(key, value);
    });
  }

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
    });
  } catch (cause) {
    throw new ApiError(
      `Cannot reach the MONTA API at ${API_BASE}. Check that the backend is running.`,
      0,
      null,
      cause,
    );
  }
  if (res.status === 401 && !retried && !path.startsWith('/auth/') && getRefreshToken()) {
    try {
      await refreshAuthToken();
      return request<T>(path, init, true);
    } catch {
      // Fall through to surface the original 401 error
    }
  }
  const requestId = res.headers.get('X-Request-ID');
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  const payload = text ? safeJson(text) : null;
  if (!res.ok) {
    throw new ApiError(messageFrom(payload) ?? `Request failed (${res.status})`, res.status, requestId, payload);
  }
  return payload as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return { detail: text.slice(0, 500) };
  }
}

function messageFrom(payload: unknown): string | null {
  if (!payload || typeof payload !== 'object') return null;
  const body = payload as Record<string, unknown>;
  if (typeof body.detail === 'string') return body.detail;
  if (Array.isArray(body.detail)) {
    // FastAPI validation errors
    return body.detail
      .map((d) => {
        const item = d as { loc?: unknown[]; msg?: string };
        const field = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : undefined;
        return field ? `${field}: ${item.msg}` : item.msg;
      })
      .filter(Boolean)
      .join('; ');
  }
  return null;
}

export const health = () => request<Health>('/health');
export const uploadLimits = () => request<UploadLimits>('/upload/limits');
export const listProjects = () => request<Project[]>('/projects');
export const getProject = (id: string) => request<ProjectDetail>(`/projects/${id}`);
export const promoteRender = (projectId: string, renderId: string, expectedPromptVersion: number) =>
  request<{ render_id: string; status: 'promoted' }>(
    `/projects/${projectId}/renders/${renderId}/promote`, {
      method: 'POST', body: JSON.stringify({ expected_prompt_version: expectedPromptVersion }),
    });
export const saveManualDraft = (id: string, body: {
  timeline: ManualTimeline | null; expected_prompt_version: number; expected_draft_revision: number;
}) => request<{ timeline: ManualTimeline | null; prompt_version: number; draft_revision: number }>(
  `/projects/${id}/manual-draft`, { method: 'PUT', body: JSON.stringify(body) });
export const getTimeline = (id: string) => request<TimelineArtifact>(`/timeline/${id}`);
export const createProject = (body: {
  title: string;
  prompt: string;
  target_platform?: string;
  edit_options?: EditOptions;
}) => request<Project>('/projects', { method: 'POST', body: JSON.stringify(body) });
export const updateProject = (id: string, body: { title?: string; prompt?: string; target_platform?: string; edit_options?: EditOptions }) =>
  request<Project>(`/projects/${id}`, { method: 'PATCH', body: JSON.stringify(body) });
export const deleteProject = (id: string) => request<void>(`/projects/${id}`, { method: 'DELETE' });
export const deleteClip = (projectId: string, clipId: string) =>
  request<void>(`/upload/${projectId}/${clipId}`, { method: 'DELETE' });
export const startPipeline = (id: string, idempotencyKey = crypto.randomUUID()) =>
  request<JobSubmission>(`/projects/${id}/pipeline`, {
    method: 'POST', headers: { 'Idempotency-Key': idempotencyKey },
  });
export const createRevision = (id: string, body: {
  prompt: string; target_platform: string; edit_options: EditOptions; idempotency_key: string;
  expected_prompt_version?: number;
}) => request<JobSubmission>(`/projects/${id}/revisions`, { method: 'POST', body: JSON.stringify(body) });
export const retryRevision = (projectId: string, jobId: string, idempotency_key: string) =>
  request<JobSubmission>(`/projects/${projectId}/jobs/${jobId}/retry`, {
    method: 'POST', body: JSON.stringify({ idempotency_key }),
  });
export const cancelRevision = (projectId: string, jobId: string) =>
  request<Job>(`/projects/${projectId}/jobs/${jobId}/cancel`, { method: 'POST' });
export const projectEvents = (id: string) => request<ProgressEvent[]>(`/projects/${id}/events`);

export async function issueAuthToken(userId: string, apiKey?: string): Promise<AuthTokenResponse> {
  const headers: Record<string, string> = {};
  if (apiKey) headers['X-API-Key'] = apiKey;
  const tokens = await request<AuthTokenResponse>('/auth/token', {
    method: 'POST',
    headers,
    body: JSON.stringify({ user_id: userId, ...(apiKey ? { api_key: apiKey } : {}) }),
  });
  setAuthTokens(tokens.access_token, tokens.refresh_token);
  return tokens;
}

export async function refreshAuthToken(): Promise<AuthTokenResponse> {
  if (refreshInFlight) return refreshInFlight;
  const refreshToken = getRefreshToken();
  if (!refreshToken) {
    throw new ApiError('No refresh token available.', 401);
  }
  refreshInFlight = request<AuthTokenResponse>('/auth/refresh', {
    method: 'POST',
    body: JSON.stringify({ refresh_token: refreshToken }),
  })
    .then((tokens) => {
      setAuthTokens(tokens.access_token, tokens.refresh_token);
      return tokens;
    })
    .catch((error) => {
      clearAuthTokens();
      throw error;
    })
    .finally(() => {
      refreshInFlight = null;
    });
  return refreshInFlight;
}

export async function revokeAuthToken(): Promise<RevokeTokenResponse> {
  const token = getAccessToken();
  const refreshToken = getRefreshToken();
  try {
    return await request<RevokeTokenResponse>('/auth/revoke', {
      method: 'POST',
      body: JSON.stringify({
        ...(token ? { token } : {}),
        ...(refreshToken ? { refresh_token: refreshToken } : {}),
      }),
    });
  } finally {
    clearAuthTokens();
  }
}

export const generateVoiceover = (body: VoiceoverRequest) =>
  request<VoiceoverResponse>(`/audio/voiceover?project_id=${encodeURIComponent(body.project_id)}`, {
    method: 'POST',
    body: JSON.stringify({
      text: body.text,
      voice: body.voice ?? 'default',
      language: body.language ?? 'en',
    }),
  });

export const createDjRemix = (body: DjRemixRequest) =>
  request<DjRemixResponse>('/audio/remix', {
    method: 'POST',
    body: JSON.stringify({ ...body, action: 'remix' }),
  });

export const createMashup = (body: MashupRequest) => {
  const query = body.secondary_url ? `?secondary_url=${encodeURIComponent(body.secondary_url)}` : '';
  return request<MashupResponse>(`/audio/mashup${query}`, {
    method: 'POST',
    body: JSON.stringify({
      project_id: body.project_id,
      prompt: body.prompt,
      mood: body.mood,
      style: body.style,
      duration_s: body.duration_s,
      track_url: body.track_url,
      action: 'mashup',
    }),
  });
};

export const extendBeat = (body: ExtendBeatRequest) =>
  request<ExtendBeatResponse>('/audio/extend', {
    method: 'POST',
    body: JSON.stringify({ ...body, action: 'extend' }),
  });

export const submitReviewFeedback = (body: ReviewFeedbackRequest) =>
  request<ReviewFeedbackResponse>('/feedback/', {
    method: 'POST',
    body: JSON.stringify({
      project_id: body.project_id,
      edit_id: body.edit_id,
      liked: body.liked ?? body.overall >= 6,
      rating: body.overall,
      tags: body.tags ?? ['human_review'],
      comment: [
        `narrative_quality=${body.narrative_quality}/10`,
        `pacing=${body.pacing}/10`,
        `shot_relevance=${body.shot_relevance}/10`,
        `audio_sync=${body.audio_sync}/10`,
        `overall=${body.overall}/10`,
        body.notes?.trim() ? `notes=${body.notes.trim()}` : null,
      ].filter(Boolean).join('; '),
      style: body.style ?? '',
      prompt_summary: body.prompt_summary ?? '',
      story_pattern: body.story_pattern ?? null,
      narrative_quality: body.narrative_quality,
      pacing: body.pacing,
      shot_relevance: body.shot_relevance,
      audio_sync: body.audio_sync,
      overall: body.overall,
      notes: body.notes ?? '',
    }),
  });

/**
 * Upload one file with real progress. Resolves with the server's per-file verdict;
 * rejects with an `ApiError` only when the request itself failed, so the caller can
 * distinguish "rejected by validation" (retry pointless) from "upload failed" (retry sensible).
 */
export function uploadFile(
  projectId: string,
  file: File,
  handlers: {
    onProgress?: (loadedBytes: number, totalBytes: number) => void;
    signal?: AbortSignal;
  } = {},
): Promise<UploadResponse> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append('files', file, file.name);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${API_BASE}/upload/${projectId}`);
    xhr.setRequestHeader(USER_HEADER, USER_ID);
    const accessToken = getAccessToken();
    if (accessToken) {
      xhr.setRequestHeader('Authorization', `Bearer ${accessToken}`);
    }
    xhr.responseType = 'text';

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) handlers.onProgress?.(event.loaded, event.total);
    };
    xhr.onload = () => {
      const requestId = xhr.getResponseHeader('X-Request-ID');
      const payload = xhr.responseText ? safeJson(xhr.responseText) : null;
      // 201 accepted, 207 mixed, 422 all rejected: all three carry per-file results.
      if ([201, 207, 422].includes(xhr.status) && payload && (payload as UploadResponse).results) {
        resolve(payload as UploadResponse);
        return;
      }
      reject(new ApiError(messageFrom(payload) ?? `Upload failed (${xhr.status})`, xhr.status, requestId, payload));
    };
    xhr.onerror = () =>
      reject(new ApiError(`Upload failed: cannot reach ${API_BASE}.`, 0, null, null));
    xhr.ontimeout = () => reject(new ApiError('Upload timed out.', 0, null, null));
    xhr.onabort = () => reject(new ApiError('Upload cancelled.', 0, null, null));
    handlers.signal?.addEventListener('abort', () => xhr.abort());
    xhr.send(form);
  });
}

/** WebSocket URL for live progress; derived from API_BASE so one env var configures both. */
export function progressSocketUrl(projectId: string): string {
  const base = new URL(API_BASE, typeof window === 'undefined' ? 'http://localhost' : window.location.href);
  base.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:';
  base.pathname = `${base.pathname.replace(/\/$/, '')}/ws/projects/${projectId}`;
  base.search = `?user=${encodeURIComponent(USER_ID)}`;
  return base.toString();
}

export function mediaUrl(path: string): string {
  const base = new URL(API_BASE, typeof window === 'undefined' ? 'http://localhost' : window.location.href);
  return new URL(path, base.origin).toString();
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '—';
  const mins = Math.floor(seconds / 60);
  const secs = seconds - mins * 60;
  return mins > 0 ? `${mins}:${secs.toFixed(0).padStart(2, '0')}` : `${secs.toFixed(1)}s`;
}

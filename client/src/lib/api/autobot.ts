/**
 * Autobot API client.
 *
 *   • `/api/ai/*`     → FastAPI proxy (thread CRUD, message reads, settings)
 *   • `/api/autobot/*` → Django direct (LLM configs, summaries)
 *
 * Streaming chat lives in `autobot-stream.ts` (SSE reader doesn't fit
 * `apiRequest`'s JSON-returning shape).
 */

import { API_BASE_URL, apiRequest } from "../api-client";

const AI_BASE = "/api/ai";
const DJANGO_BASE = "/api/autobot";

export type AutobotProvider =
  | "gemini"
  | "groq"
  | "openrouter"
  | "anthropic"
  | "openai"
  | "azure_openai"
  // LiteLLM's provider tag for build.nvidia.com — not "nvidia".
  | "nvidia_nim"
  | "custom";

export type AutobotRole = "user" | "assistant" | "system" | "tool";
export type AutobotContentType = "text/plain" | "text/markdown";
export type AutobotTone = "concise" | "balanced" | "detailed";
export type AutobotExpertise = "beginner" | "intermediate" | "expert";

/** Mirrors `autobot_api.models.LLMConfig`. `api_key` is write-only and
 * never returned by the standard serializer. */
export interface LLMConfig {
  id: string;
  name: string;
  provider: AutobotProvider;
  model_name: string;
  api_version: string;
  base_url: string;
  system_instruction: string;
  /** Input tokens the model accepts. null = Autobot detects it. */
  context_window?: number | null;
  /** Longest reply, sent as `max_tokens`. null = provider default. */
  max_output_tokens?: number | null;
  is_default: boolean;
  created_at: string;
  modified_at: string;
}

/** Mirrors Django's LLMConfigSerializer bounds (serializers.py). */
export const MIN_CONTEXT_WINDOW = 4_096;
export const MAX_CONTEXT_WINDOW = 10_000_000;
export const MIN_OUTPUT_TOKENS = 256;

/** Returned ONLY by `POST /llm-configs/<id>/reveal/`. The decrypted
 * `api_key` must NOT be persisted or logged client-side. */
export interface LLMConfigRevealed {
  id: string;
  name: string;
  provider: AutobotProvider;
  api_key: string;
  model_name: string;
  api_version: string;
  base_url: string;
  system_instruction: string;
}

export interface LLMConfigCreateBody {
  name: string;
  provider: AutobotProvider;
  api_key: string;
  model_name: string;
  api_version?: string;
  base_url?: string;
  system_instruction?: string;
  context_window?: number | null;
  max_output_tokens?: number | null;
  is_default?: boolean;
}

/** Omit `api_key` to keep the existing encrypted value untouched. */
export type LLMConfigUpdateBody = Partial<LLMConfigCreateBody>;

/** Mirrors `autobot_api.models.Thread`. */
export interface AutobotThread {
  id: string;
  title: string;
  llm_config: string | null;
  system_prompt_override: string;
  is_archived: boolean;
  last_message_at: string | null;
  created_at: string;
  modified_at: string;
  message_count?: number;
  /** Count of role=user messages — drives the long-thread guardrails. */
  user_message_count?: number;
}

export interface ThreadCreateBody {
  title?: string;
  llm_config?: string | null;
  system_prompt_override?: string;
  /** Hide from the chat-history sidebar from creation — useful for
   * tool-internal threads (inline Script Generator panel, etc.). */
  is_archived?: boolean;
}

export interface ThreadUpdateBody {
  title?: string;
  llm_config?: string | null;
  system_prompt_override?: string;
  is_archived?: boolean;
}

/** LiteLLM-compatible tool-call shape. `function.arguments` is the raw
 * JSON string the LLM produced. */
export interface AutobotToolCall {
  id: string;
  type: "function";
  function: {
    name: string;
    arguments: string;
  };
}

/** Mirrors `autobot_api.models.Message`. */
export interface AutobotMessage {
  id: string;
  role: AutobotRole;
  content: string;
  content_type: AutobotContentType;
  provider: string;
  model_name: string;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  tool_calls: AutobotToolCall[];
  tool_call_id: string;
  client_id: string;
  /** "/" menu intent the user picked (user messages only; null if typed). */
  intent?: string | null;
  /** "@" mentions (user messages only): ids + names of the user's own
   * workflows / scripts / servers / credentials. */
  mentions?: AutobotMention[] | null;
  created_at: string;
}

/** Mirrors `Message.mentions` items (Django validates the shape). */
export interface AutobotMention {
  kind: "workflow" | "script" | "server" | "credential";
  id: string;
  name: string;
  vault_id?: string;
  vault?: string;
  credential_id?: string;
}

export interface AutobotSummary {
  id: string;
  up_to_message: string;
  summary_text: string;
  summary_tokens: number | null;
  /** Prompt tokens it replaced (previous summary + folded messages);
   * `replaced_tokens − summary_tokens` = tokens freed. Null on older rows. */
  replaced_tokens?: number | null;
  /** How it was made: "auto" (background), "inline" (before a reply) or
   * "manual" (the Summarize button). Absent on older rows. */
  trigger?: string;
  created_at: string;
}

/** Mirrors `autobot_api.models.UserSettings`. */
export interface UserSettings {
  default_llm_config: string | null;
  /** Personal model that writes summaries. null = Autobot picks. */
  summarizer_llm_config?: string | null;
  tone: AutobotTone;
  expertise: AutobotExpertise;
  language: string;
  custom_instructions: string;
  created_at: string;
  modified_at: string;
}

export type UserSettingsUpdateBody = Partial<
  Pick<
    UserSettings,
    | "default_llm_config"
    | "summarizer_llm_config"
    | "tone"
    | "expertise"
    | "language"
    | "custom_instructions"
  >
>;

export interface PaginatedThreads {
  threads: AutobotThread[];
  total_count: number;
  total_pages: number;
  current_page: number;
  page_size: number;
}

export interface PaginatedMessages {
  messages: AutobotMessage[];
  total_count: number;
  total_pages: number;
  current_page: number;
  page_size: number;
}

export interface PaginatedSummaries {
  summaries: AutobotSummary[];
  total_count: number;
  total_pages: number;
  current_page: number;
  page_size: number;
}

/** `is_archived` contract on `GET /threads/`:
 *   omitted → active only, "true" → archived only, "all" → both. */
export type ThreadArchiveFilter = "active" | "archived" | "all";

const buildThreadListQuery = (
  page: number,
  pageSize: number,
  filter: ThreadArchiveFilter,
): string => {
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  if (filter === "archived") params.set("is_archived", "true");
  else if (filter === "all") params.set("is_archived", "all");
  return params.toString();
};

export const listThreads = async (
  token: string,
  page: number = 1,
  pageSize: number = 20,
  filter: ThreadArchiveFilter = "active",
): Promise<PaginatedThreads> => {
  const qs = buildThreadListQuery(page, pageSize, filter);
  const response = await apiRequest(`${AI_BASE}/threads/?${qs}`, {}, token);
  return response.data;
};

export const createThread = async (
  token: string,
  body: ThreadCreateBody = {},
): Promise<AutobotThread> => {
  const response = await apiRequest(
    `${AI_BASE}/threads/`,
    { method: "POST", body: JSON.stringify(body) },
    token,
  );
  return response.data;
};

export const getThread = async (
  token: string,
  id: string,
): Promise<AutobotThread> => {
  const response = await apiRequest(`${AI_BASE}/threads/${id}/`, {}, token);
  return response.data;
};

export const patchThread = async (
  token: string,
  id: string,
  body: ThreadUpdateBody,
): Promise<AutobotThread> => {
  const response = await apiRequest(
    `${AI_BASE}/threads/${id}/`,
    { method: "PATCH", body: JSON.stringify(body) },
    token,
  );
  return response.data;
};

export const deleteThread = async (
  token: string,
  id: string,
): Promise<void> => {
  await apiRequest(
    `${AI_BASE}/threads/${id}/`,
    { method: "DELETE" },
    token,
  );
};

// Messages: READ only here — writes happen via the stream.
// `ordering` defaults to oldest-first; pass "-created_at" for the
// latest-first paging the chat uses (reverse infinite scroll).
export const listMessages = async (
  token: string,
  threadId: string,
  page: number = 1,
  pageSize: number = 50,
  ordering: "created_at" | "-created_at" = "created_at",
): Promise<PaginatedMessages> => {
  const qs = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
    ordering,
  }).toString();
  const response = await apiRequest(
    `${AI_BASE}/threads/${threadId}/messages/?${qs}`,
    {},
    token,
  );
  return response.data;
};

export const getSettings = async (token: string): Promise<UserSettings> => {
  // Auto-created on first GET by Django; always returns 200.
  const response = await apiRequest(`${AI_BASE}/settings/`, {}, token);
  return response.data;
};

export const patchSettings = async (
  token: string,
  body: UserSettingsUpdateBody,
): Promise<UserSettings> => {
  const response = await apiRequest(
    `${AI_BASE}/settings/`,
    { method: "PATCH", body: JSON.stringify(body) },
    token,
  );
  return response.data;
};

export const listLLMConfigs = async (
  token: string,
): Promise<LLMConfig[]> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/llm-configs/`,
    {},
    token,
  );
  // Unpaginated DRF list — `data` is the raw array.
  return response.data;
};

export const createLLMConfig = async (
  token: string,
  body: LLMConfigCreateBody,
): Promise<LLMConfig> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/llm-configs/`,
    { method: "POST", body: JSON.stringify(body) },
    token,
  );
  return response.data;
};

export const getLLMConfig = async (
  token: string,
  id: string,
): Promise<LLMConfig> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/llm-configs/${id}/`,
    {},
    token,
  );
  return response.data;
};

export const patchLLMConfig = async (
  token: string,
  id: string,
  body: LLMConfigUpdateBody,
): Promise<LLMConfig> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/llm-configs/${id}/`,
    { method: "PATCH", body: JSON.stringify(body) },
    token,
  );
  return response.data;
};

export const deleteLLMConfig = async (
  token: string,
  id: string,
): Promise<void> => {
  await apiRequest(
    `${DJANGO_BASE}/llm-configs/${id}/`,
    { method: "DELETE" },
    token,
  );
};

/** Returns the plaintext api_key — fetch on demand, never persist it.
 * Used by the Customize modal's "Show key" affordance. */
export const revealLLMConfig = async (
  token: string,
  id: string,
): Promise<LLMConfigRevealed> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/llm-configs/${id}/reveal/`,
    { method: "POST" },
    token,
  );
  return response.data;
};

export const listSummaries = async (
  token: string,
  threadId: string,
  page: number = 1,
  pageSize: number = 20,
): Promise<PaginatedSummaries> => {
  const qs = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
  }).toString();
  const response = await apiRequest(
    `${DJANGO_BASE}/threads/${threadId}/summaries/?${qs}`,
    {},
    token,
  );
  return response.data;
};

export interface SummaryCreateBody {
  up_to_message: string;
  summary_text: string;
  summary_tokens?: number;
}

export const createSummary = async (
  token: string,
  threadId: string,
  body: SummaryCreateBody,
): Promise<AutobotSummary> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/threads/${threadId}/summaries/`,
    { method: "POST", body: JSON.stringify(body) },
    token,
  );
  return response.data;
};

/** Prompt tokens a summary saves per message from here on, or null when the
 * row predates the measurement. */
export const summaryFreedTokens = (summary: AutobotSummary): number | null =>
  summary.replaced_tokens == null
    ? null
    : Math.max(0, summary.replaced_tokens - (summary.summary_tokens ?? 0));

/** The summary Autobot currently works from (Django lists newest first), or
 * null when the chat has none. Older summaries are folded into the newest. */
export const getLatestSummary = async (
  token: string,
  threadId: string,
): Promise<AutobotSummary | null> => {
  const page = await listSummaries(token, threadId, 1, 1);
  return page.summaries?.[0] ?? null;
};

// ── Summarize button + model limits ─────────────────────────────────
// Raw fetch, not `apiRequest`: these answer 429 (cooldown / free quota) and
// 502 (model trouble) as ordinary outcomes, which `apiRequest` would turn
// into the full-page /limit-exceeded and /server-error screens.

export class AutobotRequestError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

const rawAutobotRequest = async <T>(
  token: string,
  path: string,
  init: RequestInit = {},
): Promise<T> => {
  const isJWT = token.split(".").length === 3;
  const res = await fetch(`${API_BASE_URL}${AI_BASE}${path}`, {
    ...init,
    headers: {
      Authorization: isJWT ? `Bearer ${token}` : token,
      ...(init.body ? { "Content-Type": "application/json" } : {}),
    },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    // Envelope `message` (ours) or slowapi's `error` ("Rate limit exceeded…").
    const message =
      (typeof body?.message === "string" && body.message) ||
      (res.status === 429
        ? "Too many requests — try again in a minute."
        : "Something went wrong. Please try again.");
    throw new AutobotRequestError(message, res.status);
  }
  return body?.data as T;
};

export type SummarizeResult =
  | {
      summarized: true;
      summary: AutobotSummary;
      folded_messages: number;
      /** Absent on an older Autobot. */
      freed_tokens?: number;
    }
  | { summarized: false; reason: "nothing_new" };

/** Fold every turn but the latest into the chat's summary now.
 *
 * `refreshId` (a UUID) lets the caller keep the server's token fresh while
 * a slow summarizer runs — post new tokens with `refreshStreamToken(token,
 * threadId, refreshId)`; without it the save can fail once the click's
 * Clerk token expires. */
export const summarizeThread = (
  token: string,
  threadId: string,
  refreshId?: string,
): Promise<SummarizeResult> =>
  rawAutobotRequest<SummarizeResult>(
    token,
    `/threads/${threadId}/summarize/`,
    {
      method: "POST",
      body: JSON.stringify(refreshId ? { refresh_id: refreshId } : {}),
    },
  );

export interface ModelLimits {
  provider: string;
  model: string;
  context_window: number;
  /** "override" | "litellm" | "table" | "litellm-other-hosts(N)" | "default" */
  source: string;
}

/** The context window Autobot would assume when the form field is blank. */
export const getModelLimits = (
  token: string,
  provider: string,
  model: string,
  signal?: AbortSignal,
): Promise<ModelLimits> => {
  const qs = new URLSearchParams({ provider, model }).toString();
  return rawAutobotRequest<ModelLimits>(token, `/model-limits/?${qs}`, {
    signal,
  });
};

/** Matches Django's `_bucket_stats` shape. */
export interface DashboardBucket {
  requests: number;
  /** Includes what writing conversation summaries cost. */
  total_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  avg_tokens_per_request: number;
  admin_tokens: number;
  byo_tokens: number;
  /** Summaries written in this window and their tokens (web chat only;
   * absent on older servers). */
  summaries?: number;
  summary_tokens?: number;
  /** Messages you sent in this window (`requests` counts model calls — one
   * per tool round). Web chat only; absent on older servers. */
  messages?: number;
  avg_tokens_per_message?: number;
  model_usage: Array<{
    provider: string;
    model: string;
    count: number;
  }>;
}

/** Admin-pool daily quota. `limit === 0` means the cap is disabled —
 *  the dashboard should hide the quota tile in that case. */
export interface AdminQuota {
  used: number;
  limit: number;
  remaining: number;
}

export type DashboardSpan = "today" | "last_7d" | "last_30d" | "all_time";

export interface AutobotDashboardData {
  today: DashboardBucket;
  last_7d: DashboardBucket;
  /** Absent on servers older than the dashboard redesign. */
  last_30d?: DashboardBucket;
  all_time: DashboardBucket;
  admin_quota: AdminQuota;
}

export const getDashboard = async (
  token: string,
): Promise<AutobotDashboardData> => {
  const response = await apiRequest(`${AI_BASE}/dashboard/`, {}, token);
  return response.data;
};

/** One message sent today, with everything Autobot did to answer it. */
export interface DashboardRequest {
  id: string;
  thread_id: string;
  thread_title: string;
  created_at: string;
  /** First 140 characters of the message. */
  message: string;
  intent: string | null;
  /** null on messages sent before modes were recorded. */
  mode: "research" | "generation" | "execution" | null;
  /** Message → last saved step; null when nothing came back. */
  duration_seconds: number | null;
  model_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  tools: Array<{ name: string; count: number; errors: number }>;
  provider: string;
  model: string;
  is_byo: boolean;
  /** False when the turn ended without a reply (error, stop, still running). */
  answered: boolean;
}

export interface DashboardToolStat {
  name: string;
  calls: number;
  errors: number;
  avg_seconds: number | null;
  /** Tokens the results added to the prompt. */
  result_tokens: number;
  /** Tokens of the model calls that chose this tool (split per call). */
  round_tokens: number;
  /** Some results predate exact counting — estimated from their length. */
  estimated: boolean;
}

export type DashboardModeCounts = Record<
  "research" | "generation" | "execution" | "unknown",
  number
>;

export interface DashboardActivity {
  requests_today: DashboardRequest[];
  requests_today_total: number;
  tools: Record<DashboardSpan, DashboardToolStat[]>;
  modes: Record<DashboardSpan, DashboardModeCounts>;
}

/** Per-request and per-tool detail (Django direct). Throws on older servers
 * without the endpoint — the dashboard then hides those cards. */
export const getDashboardActivity = async (
  token: string,
): Promise<DashboardActivity> => {
  const response = await apiRequest(
    `${DJANGO_BASE}/dashboard/activity/`,
    {},
    token,
  );
  return response.data;
};

/** SageCode (the `sagex` terminal agent) usage — Django `sage_api` `_usage_bucket`.
 *  Same shape as the web chat's buckets; a "request" is one Sage reply. */
export interface SageUsageBucket extends DashboardBucket {
  tool_calls: number;
  conversations: number;
}

export interface SageUsageData {
  today: SageUsageBucket;
  last_7d: SageUsageBucket;
  all_time: SageUsageBucket;
  /** Last 7 UTC days, oldest first, today last. */
  daily: Array<{ date: string; requests: number; total_tokens: number }>;
  devices: Array<{ device: string; requests: number; total_tokens: number }>;
}

/** Throws on servers without SageCode usage (404) — callers hide the tab. */
export const getSageUsage = async (token: string): Promise<SageUsageData> => {
  const response = await apiRequest(`/api/sage/usage/`, {}, token);
  return response.data;
};

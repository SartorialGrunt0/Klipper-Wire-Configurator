import type { PrinterMemory } from '../../stores/printerMemoryStore';
import type { ChatReference } from '../../utils/chatReferences';
import type { WorkLedgerRow } from '../../utils/chatWorkLedger';
import { request } from './http';

/* ── AI Chat ─────────────────────────────────────────── */

export type AiChatRole = 'system' | 'user' | 'assistant';

export interface AiChatRequest {
  messages: Array<{ role: AiChatRole; content: string }>;
  apiKey: string;
  model?: string;
  apiUrl?: string;
  apiProvider?: string;
  /** Client-generated id used to signal a user-initiated stop. */
  requestId?: string;
  /** Maximum number of tokens the provider should generate. */
  maxTokens?: number;
  /** Sampling temperature for the provider (0-2). Omit for provider default. */
  temperature?: number;
  /** Tool-calling protocol override: 'auto' (scheme split), 'native', 'text'. */
  toolProtocol?: 'auto' | 'native' | 'text';
  /**
   * Reasoning effort for openai-compatible endpoints ('default' = send
   * nothing). The backend forwards the string verbatim as top-level
   * reasoning_effort and ONLY for that provider.
   */
  reasoningEffort?: string;
  /**
   * Loaded user-config content (filename -> {content, label}) for the
   * backend's config-grounding fallback. Held server-side only — it is NOT
   * injected into the prompt; the backend uses it when the model answers a
   * question without calling any tool.
   */
  contextFiles?: Record<string, { content: string; label: string }>;
  /**
   * Context the user attached explicitly in the docked panel — highlighted
   * line ranges, pinned tree rows. Sent structured; the backend renders them
   * into one trailing system message (omitted entirely when empty, so an
   * ordinary turn's prompt is byte-identical to before this feature).
   */
  context_references?: ChatReference[];
  /**
   * Names of the skills whose load_skill actually ran in this conversation
   * (derived client-side from the stored tool trace — utils/chatSkillTrace).
   * Conversation-scoped sticky armament (W4-R2 generalization of the old
   * editSkillLoaded boolean): names whose load_skill actually ran —
   * 'config-editing' starts the backend gate open and re-injects the edit
   * body with the write tools (atomic armament); sticky knowledge skills
   * ('macro-authoring') re-inject their body at the trailing seam and
   * NEVER arm write tools. Harness `editSkill` (backend-only field) still
   * wins for the edit gate.
   */
  loadedSkills?: string[];
  /**
   * Conversation work-ledger (W6): per-section outcomes of the model's
   * write tools — staged rows plus kept/undone decisions plus failures
   * with the harness's own error line (derived client-side from the
   * stored tool trace + workLedgerStore, utils/chatWorkLedger). Names +
   * verdicts only — no payloads. The backend renders it verbatim as one
   * trailing system message and never interprets it (review law).
   * Omitted when empty.
   */
  workLedger?: WorkLedgerRow[];
  /**
   * C1 cache-stability: the absolute user-turn count of the sent trail
   * INCLUDING the message being sent — the same count law as each row's
   * turnOrdinal (utils/chatWorkLedger.countUserTurns). Lets the backend
   * renderer anchor offset-only rows on an absolute turn instead of
   * re-deriving a moving "previous turn" label, keeping the ledger block
   * append-only so the provider's prefix cache survives across turns.
   * Meaningless without a workLedger; ignored when absent (legacy).
   */
  workLedgerCurrentTurn?: number;
  /**
   * W8 pre-flight: the model's REAL context window already probed this
   * session via /ai/context-window (contextPressureStore). Lets the
   * backend refuse an obviously-over prompt without a provider round-trip
   * (llama.cpp hangs instead of erroring there). Omitted/null when the
   * probe hasn't settled or doesn't match this exact apiUrl+model — the
   * backend then never blocks (W7 law: silence over guessing).
   */
  knownContextWindow?: number | null;
}


export interface AiToolCallDetail {
  name: string;
  /** JSON string of the tool arguments (capped server-side). */
  arguments: string;
  /** Text result of the tool execution (capped server-side). */
  output: string;
  outputTruncated?: boolean;
}

/** One provider call inside a /ai/chat run (W7 keeps promptTokens for pressure). */
export interface AiChatUsageEvent {
  promptTokens?: number | null;
  completionTokens: number;
  reasoningTokens?: number | null;
  /** C3: cached prefix tokens of this request's prompt (llama.cpp/OpenAI
   *  prompt_tokens_details.cached_tokens; Anthropic cache_read_input_tokens).
   *  Undefined when the provider doesn't report cache telemetry. */
  cachedTokens?: number | null;
  finishReason: string;
  /** Which leg of the loop produced it ('initial', 'steer-N', 'retry', …). */
  context?: string;
}

export interface AiChatUsage {
  completionTokens: number;
  reasoningTokens: number;
  ackReprompts?: number;
  /** Prompt tokens of the LAST provider call that reported usage. */
  lastPromptTokens?: number | null;
  /** C3: cached prefix tokens of that same last call — the prefix the NEXT
   *  turn continues from. Null/undefined when no call reported it. */
  lastCachedTokens?: number | null;
  events: AiChatUsageEvent[];
  truncated: boolean;
}

export interface AiChatResponse {
  content?: string;
  error?: string;
  /**
   * W8: structured error kind on the /ai/chat error payload. Currently
   * only 'context_overflow' (pre-flight refusal or mapped provider
   * context-length error) — the banner keys on THIS, never on the prose.
   */
  errorCode?: string;
  stopped?: boolean;
  mcpToolTurns?: number;
  mcpToolNames?: string[];
  /**
   * Per-request provider usage (W7): `lastPromptTokens` is the prompt size
   * of the LATEST provider call in the loop — the context-pressure signal.
   * Null/undefined whenever a provider omits usage.prompt_tokens.
   */
  usage?: AiChatUsage;
  /** Executed tool calls with arguments + output, in execution order. */
  toolCalls?: AiToolCallDetail[];
  /** Number of empty-response re-prompts the backend performed before content. */
  repromptCount?: number;
  /**
   * Tool-mediated editing (product behavior): changes staged by the
   * config_edit/config_write write tools. Server-validated (delta vs the
   * sent live state); the approval-card rail consumes these INSTEAD of
   * parsing prose cfg blocks. Null when nothing was staged.
   */
  pendingEdits?: PendingConfigEdit[] | null;
  /** Write-tool call count for this reply (Gate 1 oscillation telemetry). */
  editAttempts?: number | null;
  /**
   * Post-hoc edit review: the request's whole change set — one record per
   * edit the model made, in order, plus the summary grouped by file and
   * section. Null when nothing was staged.
   */
  changeSet?: ChangeSetPayload | null;
  /** Mid-loop steers the user sent while this request ran ({turn, text}). */
  steers?: Array<{ turn: number; text: string }>;
}

/**
 * One edit the model made (backend: EditSession._record_edit). Identity is
 * its file and section — never a line number, which is navigation plumbing.
 */
export interface ChangeSetEdit {
  id: string;
  file: string;
  section: string;
  /** set_param only; '' for body ops. */
  key: string;
  op: string;
  summary: string;
  added: number;
  removed: number;
  /** Compact unified diff of this op alone — what a collapsed row unfolds. */
  diffText: string;
  advisories?: Array<{ severity?: string; section?: string; param?: string; message?: string }>;
  /** A later edit rewrote this same target: shown, but not counted. */
  superseded: boolean;
  supersededBy: string;
}

export interface ChangeSetSection {
  file: string;
  section: string;
  added: number;
  removed: number;
  /** Ids of the surviving edits in this section, in order. */
  edits: string[];
  advisories: { error: number; warning: number; other: number };
}

export interface ChangeSetFile {
  file: string;
  added: number;
  removed: number;
  sections: ChangeSetSection[];
  /**
   * The file as it stood BEFORE this request's first edit to it — the frame
   * the text view's pane diffs against, so it can show the WHOLE document
   * with the changed lines marked instead of the neighbourhood of each hunk
   * (SIR 2026-10-03). The client already holds the current text (it is the
   * buffer); this half only ever existed server-side. Shipped once per FILE,
   * never once per edit — that is what `ChangeSetEdit.diffText` is for.
   *
   * Absent on a payload from a server that predates it; the pane then falls
   * back to rendering the rows' own diffs.
   */
  beforeText?: string;
}

export interface ChangeSetPayload {
  /** Chronological — the transcript is history, so order carries meaning. */
  edits: ChangeSetEdit[];
  /** Grouped — the decision surface, so identity is what matters. */
  files: ChangeSetFile[];
  totalAdded: number;
  totalRemoved: number;
  createdFiles: string[];
}

/** One staged write-tool change (backend services/ai_edit_tools.py). */
export interface PendingConfigEdit {
  file: string;
  op: string;
  summary: string;
  /** Full post-op content of the file ('' when op === 'delete_file'). */
  newText: string;
  /** New warnings the server attached (non-blocking). */
  advisories?: Array<{
    filename: string;
    severity: string;
    section: string;
    param: string;
    message: string;
    code?: string;
  }>;
}

/**
 * Thrown when the user presses Stop and the backend confirms cancellation
 * (or the client-side AbortController fires).
 */
export class ChatStoppedError extends Error {
  constructor() {
    super('Chat stopped by user.');
    this.name = 'ChatStoppedError';
  }
}

/**
 * W8: thrown when the backend answers the structured context-overflow
 * error (its own pre-flight refusal, or a provider context-length error it
 * mapped). Typed so ChatDialog can show the actionable overflow banner
 * instead of the generic red error text — the two share no prose matching.
 */
export class AiContextOverflowError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'AiContextOverflowError';
  }
}

export interface ListModelsResponse {
  models: string[];
  error?: string;
}

/** Credentials shape for the W7 context-window probe (same as /ai/models). */
export interface ContextWindowCredentials {
  apiKey: string
  apiUrl: string;
  /** Provider id ('openai-compatible', 'chatgpt', …) — the backend validates. */
  apiProvider: string;
  model: string;
}

/**
 * Probe the provider for the model's REAL context window (router n_ctx,
 * not the model card). Best-effort by contract: any failure answers null
 * and the caller stays silent rather than guessing a budget.
 */
export async function fetchContextWindow(creds: ContextWindowCredentials): Promise<number | null> {
  try {
    const res = await fetch('/ai/context-window', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(creds),
    });
    if (!res.ok) return null;
    const data = (await res.json()) as { contextWindow?: number | null };
    return typeof data.contextWindow === 'number' && data.contextWindow > 0 ? data.contextWindow : null;
  } catch {
    return null;
  }
}

/**
 * List models available from the configured provider.
 *
 * Goes through the backend (/ai/models) instead of the browser hitting the
 * provider directly: cloud endpoints would CORS-fail from the SPA, and the
 * API key belongs in a request body, not a query string. The backend derives
 * the provider's model-list URL from the chat URL and returns just the ids.
 */
export async function listModels(
  provider: string,
  apiUrl: string,
  apiKey = '',
): Promise<ListModelsResponse> {
  try {
    const res = await fetch('/ai/models', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ apiProvider: provider, apiUrl, apiKey }),
    });
    if (!res.ok) {
      return { models: [], error: `Failed to list models (HTTP ${res.status})` };
    }
    const data = (await res.json()) as ListModelsResponse;
    return {
      models: Array.isArray(data.models) ? data.models : [],
      error: data.error,
    };
  } catch {
    return { models: [], error: 'Failed to reach the backend' };
  }
}

export interface ReasoningLevelsResponse {
  levels: string[];
  /** 'props' = authoritative from the endpoint; null = nothing advertised. */
  source: 'props' | null;
  error?: string;
}

/**
 * Probe the reasoning-effort levels an OpenAI-compatible endpoint accepts
 * for ONE model (same server-side-proxy rationale as listModels: CORS + key
 * handling). Probing a router may boot the model, so only the SELECTED model
 * is ever probed — never the whole list.
 */
export async function probeReasoningLevels(
  provider: string,
  apiUrl: string,
  apiKey: string,
  model: string,
): Promise<ReasoningLevelsResponse> {
  try {
    const res = await fetch('/ai/reasoning-levels', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ apiProvider: provider, apiUrl, apiKey, model }),
    });
    if (!res.ok) {
      return { levels: [], source: null, error: `Failed to probe reasoning levels (HTTP ${res.status})` };
    }
    const data = (await res.json()) as ReasoningLevelsResponse;
    return {
      levels: Array.isArray(data.levels) ? data.levels : [],
      source: data.source === 'props' ? 'props' : null,
      error: data.error,
    };
  } catch {
    return { levels: [], source: null, error: 'Failed to reach the backend' };
  }
}

export async function aiChat(req: AiChatRequest, signal?: AbortSignal): Promise<AiChatResponse> {
  const res = await fetch('/ai/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
    signal,
  });
  if (!res.ok) throw new Error(`AI chat failed: ${res.statusText}`);
  const data = (await res.json()) as AiChatResponse;
  if (data.stopped) throw new ChatStoppedError();
  return data;
}

/**
 * Best-effort request to cancel an in-flight /ai/chat call.
 * The client-side AbortController already stops the UI wait; this tells
 * the backend to stop spending provider calls / tool work.
 */
export async function stopChat(requestId: string): Promise<void> {
  try {
    await fetch('/ai/chat/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requestId }),
    });
  } catch {
    // Best-effort only — ignore network failures here.
  }
}

// ── Mid-loop progress (Phase 6.5.4) ──────────────────────────────────

export interface ChatProgressPoll {
  pending: boolean;
  turn?: number;
  narration?: string;
  toolNames?: string[];
  elapsedMs?: number;
  /**
   * The change set as it accumulates (post-hoc review): per-file NET text,
   * the same shape the finished reply carries, so the client applies
   * snapshots idempotently instead of replaying deltas.
   */
  stagedEdits?: PendingConfigEdit[];
  changeSet?: ChangeSetPayload | null;
}

/** Poll mid-loop progress for an in-flight /ai/chat request. Best-effort:
 *  any network/parse failure reads as "no progress" (display-only rail). */
export async function pollChatProgress(requestId: string): Promise<ChatProgressPoll> {
  try {
    const res = await fetch(`/ai/chat/progress?requestId=${encodeURIComponent(requestId)}`);
    if (!res.ok) return { pending: false };
    const data = (await res.json()) as ChatProgressPoll;
    return data && data.pending === true ? data : { pending: false };
  } catch {
    return { pending: false };
  }
}

// ── Mid-loop steering (post-hoc review, 2026-10-02) ──────────────────

export interface SteerResult {
  accepted: boolean;
  queued?: number;
  reason?: string;
}

/**
 * Send a mid-request steer: the user's message is queued and injected as a
 * real user turn at the next tool-turn boundary of the in-flight request.
 * `accepted: false` means there is nothing in flight — the caller should
 * treat the message as an ordinary new turn instead.
 */
export async function steerChat(requestId: string, message: string): Promise<SteerResult> {
  try {
    const res = await fetch('/ai/chat/steer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requestId, message }),
    });
    if (!res.ok) return { accepted: false };
    return (await res.json()) as SteerResult;
  } catch {
    return { accepted: false };
  }
}

// ── Approval gate (tool-mediated edits, Phase 2) ─────────────────────

export interface ApprovalCard {
  approvalId: string;
  file: string;
  op: string;
  summary: string;
  diff: { file: string; before: string; after: string } | null;
  advisories: Array<{ severity?: string; section?: string; param?: string; message?: string }>;
  /** Seconds remaining before auto-decline (backend clock, per poll). */
  timeoutSeconds: number;
}

export type ApprovalPoll = ({ pending: false } | ({ pending: true } & ApprovalCard));

/** Poll the pending approval card for an in-flight /ai/chat request. */
export async function pollChatApproval(requestId: string): Promise<ApprovalPoll> {
  try {
    const res = await fetch(`/ai/chat/approval?requestId=${encodeURIComponent(requestId)}`);
    if (!res.ok) return { pending: false };
    const data = (await res.json()) as ApprovalPoll;
    return data && data.pending === true ? data : { pending: false };
  } catch {
    return { pending: false };
  }
}

export interface ApprovalDecisionResult {
  status: 'ok' | 'not_found' | 'already_decided' | 'invalid' | 'invalidated';
  reason?: string;
  newErrors?: Array<{ section?: string; param?: string; message?: string }>;
}

/**
 * Decide a pending approval card. An approve carries the frontend's
 * LATEST file contents so the server re-validates (manual edits during
 * the pending window never clobber); 'invalidated' means the card is
 * still open with a reason.
 */
export async function decideChatApproval(
  approvalId: string,
  decision: 'approve' | 'decline',
  contextFiles: Record<string, { content: string; label: string }>,
  reason = '',
): Promise<ApprovalDecisionResult> {
  const res = await fetch('/ai/chat/approval', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approvalId, decision, reason, contextFiles }),
  });
  if (!res.ok) throw new Error(`Approval decision failed: ${res.statusText}`);
  return (await res.json()) as ApprovalDecisionResult;
}

// ── AI state + chat history (local files, gitignored) ────────────────

export interface AiStateFile {
  settings?: unknown;
  messages?: unknown[];
}

export interface AiHistoryFile {
  conversations?: unknown[];
}

/** Load AI settings + the in-progress conversation from the local file. */
export async function loadAiState(): Promise<AiStateFile> {
  try {
    const res = await fetch('/ai/state');
    if (!res.ok) return {};
    return (await res.json()) as AiStateFile;
  } catch {
    return {};
  }
}

/** Persist AI settings + the in-progress conversation to the local file. */
export async function saveAiState(state: AiStateFile): Promise<void> {
  try {
    const res = await fetch('/ai/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(state),
    });
    // Best-effort — a failed save must not break the chat UI, but a
    // rejected POST (500, proxy error) is invisible without this line:
    // the transcript just never persists (PR #50 C3).
    if (!res.ok) console.warn(`ai state save rejected: HTTP ${res.status}`);
  } catch {
    // transport-level failure — same best-effort posture
  }
}

/** One saved conversation WITHOUT its message bodies (slim list entry).
 *  The archive's bodies are mostly tool traces + edit-diff text (multi-MB
 *  on a well-used printer); a page load only renders this list. */
export interface AiConversationMeta {
  id: string;
  title: string;
  timestamp: number;
  messageCount: number;
  userCount: number;
  assistantCount: number;
}

/** Slim history list — the default page-load payload. */
export async function loadAiHistoryMeta():
  Promise<{ slim?: boolean; conversations?: AiConversationMeta[] | unknown[] }> {
  try {
    const res = await fetch('/ai/history');
    if (!res.ok) return {};
    return await res.json();
  } catch {
    return {};
  }
}

/** One conversation's full body, fetched lazily when it is opened.
 *  Resolves null when the conversation is gone (404 or transport error). */
export async function getAiHistoryConversation(id: string): Promise<unknown | null> {
  try {
    const res = await fetch(`/ai/history/${encodeURIComponent(id)}`);
    if (!res.ok) return null;
    return (await res.json())?.conversation ?? null;
  } catch {
    return null;
  }
}

/** Prepend one conversation server-side (the meta-only store cannot
 *  rewrite the whole archive — it does not hold the other bodies). */
export async function appendAiHistoryConversation(conversation: unknown): Promise<void> {
  try {
    const res = await fetch('/ai/history/append', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation }),
    });
    // A silently rejected append loses a whole conversation at reload
    // (PR #50 C3) — same best-effort posture, but say so.
    if (!res.ok) console.warn(`ai history append rejected: HTTP ${res.status}`);
  } catch {
    // Best-effort — a failed save shouldn't break the chat UI.
  }
}

/** Remove one conversation from the file server-side. */
export async function deleteAiHistoryConversationFile(id: string): Promise<void> {
  try {
    await fetch('/ai/history/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    });
  } catch {
    // Best-effort.
  }
}

/** Empty the history file server-side. */
export async function clearAiHistoryFile(): Promise<void> {
  try {
    await fetch('/ai/history/clear', { method: 'POST' });
  } catch {
    // Best-effort.
  }
}

/** Persist the saved chat history to the local file. */
export async function saveAiHistory(history: AiHistoryFile): Promise<void> {
  try {
    await fetch('/ai/history', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(history),
    });
  } catch {
    // Best-effort — a failed save shouldn't break the chat UI.
  }
}

/** G-code registry projection for editor completion (same source as validation). */
export interface GcodeCommandsPayload {
  source_rev: string | null;
  commands: Record<
    string,
    {
      requires_sections: string[];
      requires_mode: string | null;
      requires_flags: Record<string, string>;
      extra: string | null;
      simulated: boolean;
    }
  >;
}

/** Load the G-code command registry once for completion. Returns null when the
 *  backend is unreachable — completion then falls back to project symbols. */
export async function getGcodeCommands(): Promise<GcodeCommandsPayload | null> {
  try {
    const res = await fetch('/api/gcode-commands');
    if (!res.ok) return null;
    return (await res.json()) as GcodeCommandsPayload;
  } catch {
    return null;
  }
}

/* ── Printer memory ──────────────────────────────────── */

export async function getPrinterMemory(): Promise<PrinterMemory> {
  return request<PrinterMemory>('/printer-memory');
}

export async function savePrinterMemory(memory: PrinterMemory): Promise<void> {
  await request('/printer-memory', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(memory),
  });
}

/* ── Macro designer trace log ─────────────────────────── */

export async function logMacroDesignerEvents(events: unknown[]): Promise<void> {
  await request('/log/macro-designer', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ events }),
  });
}

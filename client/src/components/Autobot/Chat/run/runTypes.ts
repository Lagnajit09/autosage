/**
 * Shared types + status helpers for the chat execution renderer.
 *
 * A "run" is a chat-initiated workflow run or script execution. The tool
 * results that seed one (`run_workflow`, `rerun_workflow`, `run_script`) all
 * carry `{run_id, kind, status, watch_url}`; this module normalizes the two
 * status vocabularies (workflow: queued/running/success/failed/cancelled;
 * script: pending/running/completed/failed/cancelled) into one visual model.
 */

import type { WorkflowRun, WorkflowNodeRun, ScriptExecution } from "@/utils/types";

export type RunKind = "workflow" | "script";

/**
 * One configured workflow parameter, as described by `needs_params` on a
 * `preview_workflow_run` / `run_workflow` result. Drives the rows of the
 * composer-anchored confirmation form.
 */
export interface NeedsParam {
  param_id: string;
  name: string;
  /** "string" | "number" | "boolean" | "password" */
  type: string;
  /** A value is baked into the workflow JSON — the field can be left blank. */
  has_default: boolean;
  /** type === "password"; rendered as a masked input, value POSTs to Django. */
  is_secret: boolean;
  /** "manual" (editable) | "output" (a node reference; read-only). */
  source: "manual" | "output" | string;
  /** The step this value feeds — shown so the user knows where it's used. */
  node_id?: string;
  node_label?: string;
  node_type?: string;
}

/**
 * A `run_workflow` result that returned `status:"awaiting_secret"` — the run is
 * prepared (a single-use intent exists) but waits on the user confirming params
 * in the composer form. The secret never flows through Autobot; on submit the
 * form POSTs browser→Django directly to the fulfill endpoint.
 */
export interface PendingSecret {
  runIntentId: string;
  workflowName: string;
  params: NeedsParam[];
}

/** Extract a `PendingSecret` from a tool result, or null if it isn't one. */
export const parsePendingSecret = (result: unknown): PendingSecret | null => {
  if (!result || typeof result !== "object") return null;
  const r = result as Record<string, unknown>;
  if (r.status !== "awaiting_secret" || typeof r.run_intent_id !== "string")
    return null;
  const params = Array.isArray(r.needs_params)
    ? (r.needs_params as NeedsParam[])
    : [];
  return {
    runIntentId: r.run_intent_id,
    workflowName: typeof r.name === "string" && r.name ? r.name : "this workflow",
    params,
  };
};

/** What a `run_*`/`rerun_*` tool result hands us — the seed for a live run. */
export interface RunDescriptor {
  runId: string;
  kind: RunKind;
  /** Server status at tool-return time (queued/pending). */
  status?: string;
  /** Script-only metadata echoed by `run_script` (no extra fetch needed). */
  scriptName?: string;
  serverId?: string;
  inputsPreview?: Record<string, unknown>;
  /** True when an idempotent double-call collapsed to an existing run. */
  idempotent?: boolean;
}

/** Immutable snapshot a component reads via `useRunSnapshot`. Replaced (never
 * mutated) on every update so `useSyncExternalStore` ref-equality holds. */
export interface RunSnapshot {
  runId: string;
  kind: RunKind;
  status: string;
  /** Tagged log lines (`[START] …`, `[SUCCESS] …`) for the terminal. */
  logs: string[];
  /** node_id → status (running/success/failed/skipped). Workflow only. */
  nodeStatuses: Record<string, string>;
  /** node_id → seconds. Workflow only. */
  nodeDurations: Record<string, number>;
  /** ms epoch; used for the live elapsed counter. */
  startedAtMs: number | null;
  finishedAtMs: number | null;
  /** Run-level error message once known. */
  error: string | null;
  /** Whether an SSE/poll loop is currently attached. */
  live: boolean;
  /** Script-only: the GCS log text has been pulled (or attempted). Gates the
   * one billed Class-B read so it fires once, on demand, not on every load. */
  logsFetched: boolean;
  /** Script-only: a log fetch is currently in flight (drives a spinner). */
  logsLoading: boolean;

  // ── Lazily-hydrated detail (fetched once per run) ──────────────────
  /** Resolved workflow name (or echoed script name). */
  name: string | null;
  /** Workflow only — needed to fetch the graph layout for the Graph tab. */
  workflowId: string | null;
  /** Run-level detail once fetched (masked inputs, timestamps, …). */
  workflowRun: WorkflowRun | null;
  scriptRun: ScriptExecution | null;
  /** Per-node detail (exit codes, error messages) for finished/late runs. */
  nodeRuns: WorkflowNodeRun[];
  /** Script-only echoed metadata. */
  serverId: string | null;
  inputsPreview: Record<string, unknown> | null;
}

export type RunVisual = "queued" | "running" | "success" | "failed" | "cancelled";

const TERMINAL = new Set([
  "success",
  "completed",
  "failed",
  "error",
  "cancelled",
  "canceled",
  "skipped",
]);

/** Map either status vocabulary onto the 5-state visual model. */
export const toVisualStatus = (status: string | null | undefined): RunVisual => {
  const s = (status || "").toLowerCase();
  if (s === "success" || s === "completed") return "success";
  if (s === "failed" || s === "error") return "failed";
  if (s === "cancelled" || s === "canceled") return "cancelled";
  if (s === "running") return "running";
  return "queued"; // queued | pending | "" | unknown
};

export const isTerminalStatus = (status: string | null | undefined): boolean =>
  TERMINAL.has((status || "").toLowerCase());

/** Tailwind class bundles per visual status, built on the theme `ui-*` tokens
 * (each defined per theme, so no `dark:` twins are needed). Running uses the
 * accent; success/failed use ok/bad. Status always ships with a label/glyph. */
export interface StatusTheme {
  label: string;
  /** pill background + text + border */
  pill: string;
  /** dot / accent color */
  dot: string;
  /** ReactFlow node ring + glow */
  ring: string;
  text: string;
}

export const STATUS_THEME: Record<RunVisual, StatusTheme> = {
  queued: {
    label: "Queued",
    pill: "bg-ui-sunken text-ui-ink-2 border-ui-line",
    dot: "bg-ui-ink-3",
    ring: "border-ui-line-strong",
    text: "text-ui-ink-3",
  },
  running: {
    label: "Running",
    pill: "bg-ui-accent-soft text-ui-accent-ink border-ui-accent/30",
    dot: "bg-ui-accent",
    ring: "border-ui-accent ring-4 ring-ui-accent/15",
    text: "text-ui-accent",
  },
  success: {
    label: "Success",
    pill: "bg-ui-ok/10 text-ui-ok border-ui-ok/30",
    dot: "bg-ui-ok",
    ring: "border-ui-ok/70",
    text: "text-ui-ok",
  },
  failed: {
    label: "Failed",
    pill: "bg-ui-bad/10 text-ui-bad border-ui-bad/30",
    dot: "bg-ui-bad",
    ring: "border-ui-bad/70 ring-4 ring-ui-bad/10",
    text: "text-ui-bad",
  },
  cancelled: {
    label: "Cancelled",
    pill: "bg-ui-sunken text-ui-ink-3 border-ui-line",
    dot: "bg-ui-ink-3",
    ring: "border-ui-line-strong opacity-70",
    text: "text-ui-ink-3",
  },
};

/** Per-node-kind accent — node-type identity colours, kept literal to match
 * the workflow builder (emerald/blue/amber). Not status — don't map to ui-ok/warn. */
export const NODE_KIND_ACCENT: Record<string, { tag: string; bar: string }> = {
  trigger: {
    tag: "bg-emerald-50 text-emerald-600 border-emerald-100 dark:bg-emerald-900/20 dark:text-emerald-400 dark:border-emerald-800",
    bar: "bg-emerald-400 dark:bg-emerald-500",
  },
  action: {
    tag: "bg-blue-50 text-blue-600 border-blue-100 dark:bg-blue-900/20 dark:text-blue-400 dark:border-blue-800",
    bar: "bg-blue-400 dark:bg-blue-500",
  },
  decision: {
    tag: "bg-amber-50 text-amber-600 border-amber-100 dark:bg-amber-900/20 dark:text-amber-400 dark:border-amber-800",
    bar: "bg-amber-400 dark:bg-amber-500",
  },
};

export const nodeKindAccent = (kind: string | undefined) =>
  NODE_KIND_ACCENT[(kind || "action").toLowerCase()] || NODE_KIND_ACCENT.action;

/** mm:ss for the live elapsed counter; `1m 04s` style for finished durations. */
export const formatElapsed = (seconds: number): string => {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
};

export const formatDuration = (seconds: number | null | undefined): string => {
  if (seconds == null || Number.isNaN(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m}m ${String(s).padStart(2, "0")}s`;
};

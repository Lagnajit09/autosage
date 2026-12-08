/**
 * PreviewCard — renders a `preview_workflow_run` result, the mandatory
 * side-effect-free confirmation step. Shows what WOULD run (targets, masked
 * inputs) and gates on `ready`:
 *   • ready    → a "Run it now" affordance that PREFILLS the composer (the
 *     user still presses send — confirmation must be its own turn).
 *   • !ready   → blocking reasons with a deep-link to the builder, plus the
 *     locked secret-box affordance.
 */

import { useMemo } from "react";
import { useNavigate } from "react-router-dom";
import {
  ArrowUpRight,
  ClipboardCheck,
  ListTree,
  Play,
  ShieldAlert,
  ShieldCheck,
  Workflow,
} from "lucide-react";

import { cn } from "@/lib/utils";

import { useRunPanel } from "./RunPanelProvider";
import { ParamGrid, SecretField } from "./RunFields";

interface PreviewTarget {
  node_label?: string;
  script_type?: string | null;
  script_id?: string | null;
  has_vault_binding?: boolean;
}

interface PreviewResult {
  name?: string | null;
  node_count?: number;
  targets?: PreviewTarget[];
  inputs_preview?: Record<string, unknown>;
  ready?: boolean;
  blocking?: string[];
  /** Structured run-time secrets the workflow needs (legacy/back-compat). */
  needs_secret?: Array<{ param_id?: string; name?: string }>;
  /** Every configured param; running opens a secure confirmation form. */
  needs_params?: Array<{ is_secret?: boolean }>;
}

/** Pull param ids out of a blocking message: "(parameter id(s): a, b)". */
const parseSecretIds = (blocking: string[]): string[] => {
  const ids: string[] = [];
  for (const b of blocking) {
    const m = b.match(/parameter id\(s\):\s*([^)]+)\)/i);
    if (m) ids.push(...m[1].split(",").map((s) => s.trim()).filter(Boolean));
  }
  return ids;
};

export const PreviewCard = ({
  result,
  argsJson,
}: {
  result: Record<string, unknown>;
  argsJson: string;
}) => {
  const r = result as PreviewResult;
  const { seedPrompt } = useRunPanel();
  const navigate = useNavigate();

  const blocking = Array.isArray(r.blocking) ? r.blocking : [];
  const ready = r.ready !== false && blocking.length === 0;
  const targets = Array.isArray(r.targets) ? r.targets : [];
  const name = r.name || "this workflow";

  const workflowId = useMemo(() => {
    try {
      const a = JSON.parse(argsJson);
      return typeof a?.workflow_id === "string" ? a.workflow_id : null;
    } catch {
      return null;
    }
  }, [argsJson]);

  const secretNames = useMemo(() => {
    if (Array.isArray(r.needs_secret) && r.needs_secret.length)
      return r.needs_secret.map((s) => s.name || s.param_id || "secret");
    return parseSecretIds(Array.isArray(r.blocking) ? r.blocking : []);
  }, [r.needs_secret, r.blocking]);

  const needsParams = Array.isArray(r.needs_params) ? r.needs_params : [];
  const paramCount = needsParams.length;
  const secretCount = needsParams.filter((p) => p.is_secret).length;

  return (
    <div className="my-1 w-full max-w-xl overflow-hidden rounded-lg border border-ui-line bg-ui-panel shadow-sm">
      {/* Header */}
      <div className="flex items-center justify-between gap-3 border-b border-ui-line px-3.5 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <ClipboardCheck className="h-4 w-4 shrink-0 text-ui-accent" />
          <span className="truncate text-sm font-semibold text-ui-ink">
            Run preview · {name}
          </span>
        </div>
        <span
          className={cn(
            "shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-semibold",
            ready
              ? "border-ui-ok/30 bg-ui-ok/10 text-ui-ok"
              : "border-ui-warn/30 bg-ui-warn/10 text-ui-warn",
          )}
        >
          {ready ? "Ready" : "Needs attention"}
        </span>
      </div>

      <div className="space-y-3 px-3.5 py-3">
        {typeof r.node_count === "number" && (
          <p className="flex items-center gap-1.5 text-xs text-ui-ink-3">
            <Workflow className="h-3.5 w-3.5" />
            {r.node_count} node{r.node_count === 1 ? "" : "s"}
            {targets.length > 0 && ` · ${targets.length} script step${targets.length === 1 ? "" : "s"}`}
          </p>
        )}

        {targets.length > 0 && (
          <div className="space-y-1">
            {targets.map((t, i) => (
              <div
                key={i}
                className="flex items-center gap-2 rounded-md border border-ui-line bg-ui-sunken px-2.5 py-1.5 text-xs"
              >
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ui-accent/70" />
                <span className="min-w-0 flex-1 truncate font-medium text-ui-ink">
                  {t.node_label || "Script step"}
                </span>
                {t.script_type && (
                  <span className="shrink-0 text-[11px] text-ui-ink-3">{t.script_type}</span>
                )}
                {t.has_vault_binding && (
                  <span className="shrink-0 rounded-full border border-ui-ok/30 bg-ui-ok/10 px-1.5 py-0.5 text-[10px] font-medium text-ui-ok">
                    server
                  </span>
                )}
              </div>
            ))}
          </div>
        )}

        {r.inputs_preview && Object.keys(r.inputs_preview).length > 0 && (
          <div>
            <p className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-ui-ink-3">
              <ListTree className="h-3.5 w-3.5" /> Inputs
            </p>
            <ParamGrid values={r.inputs_preview} />
          </div>
        )}

        {/* Blocking reasons (e.g. run-time secret → builder) */}
        {!ready && (
          <div className="space-y-2">
            {blocking.map((b, i) => (
              <div
                key={i}
                className="flex items-start gap-2 rounded-md border border-ui-warn/30 bg-ui-warn/10 px-3 py-2 text-xs text-ui-ink"
              >
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ui-warn" />
                <span className="break-words">{b}</span>
              </div>
            ))}
            {secretNames.length > 0 && (
              <div className="space-y-1.5">
                {secretNames.map((n) => (
                  <SecretField key={n} name={n} />
                ))}
              </div>
            )}
            {workflowId && (
              <button
                type="button"
                onClick={() => navigate(`/workflow/${workflowId}`)}
                className="inline-flex items-center gap-1.5 rounded-md border border-ui-line bg-ui-panel px-2.5 py-1 text-xs font-medium text-ui-ink-2 transition-colors hover:border-ui-accent/30 hover:bg-ui-accent-soft hover:text-ui-accent-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40"
              >
                Open in builder
                <ArrowUpRight className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        )}

        {/* Ready → prefill a confirmation (user sends it themselves) */}
        {ready && (
          <div className="space-y-2">
            {paramCount > 0 && (
              <p className="flex items-center gap-1.5 text-[11px] text-ui-ink-3">
                <ShieldCheck className="h-3.5 w-3.5 text-ui-accent" />
                Running opens a secure form to confirm {paramCount} parameter
                {paramCount === 1 ? "" : "s"}
                {secretCount > 0
                  ? ` (${secretCount} entered privately).`
                  : "."}
              </p>
            )}
            <button
              type="button"
              onClick={() => seedPrompt(`Yes, run "${name}" now.`)}
              className="inline-flex items-center gap-1.5 rounded-md bg-ui-accent px-3 py-1.5 text-xs font-semibold text-ui-on-accent transition-colors hover:bg-ui-accent/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40 focus-visible:ring-offset-1 focus-visible:ring-offset-ui-panel"
            >
              <Play className="h-3.5 w-3.5" />
              Run it now
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export default PreviewCard;

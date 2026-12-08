/**
 * Inline badge for one tool call. Collapsed by default; click to expand
 * and inspect raw arguments + result.
 */

import { CheckCircle2, ChevronDown, Loader2, XCircle } from "lucide-react";
import { useState } from "react";

export type ToolCallStatus = "running" | "done" | "error";

interface ToolCallBadgeProps {
  name: string;
  status: ToolCallStatus;
  /** Raw JSON string the LLM produced. May be malformed mid-stream. */
  argumentsJson: string;
  /** Tool's return value once it lands. `{ error: "..." }` on failure. */
  result?: Record<string, unknown>;
}

const humanLabel = (toolName: string): string => {
  const spaced = toolName.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
};

const formatJson = (raw: string): string => {
  // Fall back to the raw string for partial/malformed payloads mid-stream.
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
};

export const ToolCallBadge = ({
  name,
  status,
  argumentsJson,
  result,
}: ToolCallBadgeProps) => {
  const [expanded, setExpanded] = useState(false);
  const isError =
    status === "error" ||
    (result != null && typeof result === "object" && "error" in result);

  // Icon resolves on status — error overrides status when the tool
  // returned a `{ error }` payload even though dispatch itself succeeded.
  const Icon =
    status === "running" ? Loader2 : isError ? XCircle : CheckCircle2;
  const iconClass =
    status === "running"
      ? "h-3.5 w-3.5 text-ui-accent animate-spin"
      : isError
        ? "h-3.5 w-3.5 text-ui-bad"
        : "h-3.5 w-3.5 text-ui-ok";

  const label = humanLabel(name);
  const labelText =
    status === "running"
      ? `Working: ${label}`
      : isError
        ? `${label} (failed)`
        : label;

  return (
    <div className="max-w-full">
      <button
        type="button"
        onClick={() => status !== "running" && setExpanded((p) => !p)}
        disabled={status === "running"}
        className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40 ${
          isError
            ? "border-ui-bad/30 bg-ui-bad/10 text-ui-bad"
            : "border-ui-line bg-ui-panel text-ui-ink-2"
        } ${
          status !== "running"
            ? isError
              ? "cursor-pointer hover:bg-ui-bad/15"
              : "cursor-pointer hover:bg-ui-hover hover:text-ui-ink"
            : "cursor-default"
        }`}
      >
        <Icon className={iconClass} />
        <span>{labelText}</span>
        {status !== "running" && (
          <ChevronDown
            className={`h-3 w-3 transition-transform ${expanded ? "rotate-180" : ""}`}
          />
        )}
      </button>

      {expanded && status !== "running" && (
        <div className="mt-2 rounded-lg border border-ui-line bg-ui-panel p-3 text-xs">
          <div className="mb-2">
            <p className="mb-1 font-semibold text-ui-ink-3">
              Arguments
            </p>
            <pre className="thin-scrollbar max-h-40 overflow-auto rounded-md border border-ui-line bg-ui-sunken p-2.5 font-mono text-xs leading-relaxed text-ui-ink">
              {formatJson(argumentsJson) || "(none)"}
            </pre>
          </div>
          {result !== undefined && (
            <div>
              <p className="mb-1 font-semibold text-ui-ink-3">
                {isError ? "Error" : "Result"}
              </p>
              <pre className="thin-scrollbar max-h-60 overflow-auto rounded-md border border-ui-line bg-ui-sunken p-2.5 font-mono text-xs leading-relaxed text-ui-ink">
                {JSON.stringify(result, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default ToolCallBadge;

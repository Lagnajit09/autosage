/** Today's messages, one row each: what was asked, in which mode, how long
 * it took, what it cost and which tools ran. A row opens its chat. */

import { AlertTriangle, ArrowUpRight } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { INTENT_BY_ID } from "@/components/Autobot/Chat/intents";
import type { DashboardRequest } from "@/lib/api/autobot";
import { cn } from "@/lib/utils";

import {
  compactNumber,
  formatClock,
  formatDuration,
  formatNumber,
  toolLabel,
} from "./format";
import { Pill } from "./parts";

const MODE_LABEL: Record<string, string> = {
  research: "Research",
  generation: "Generation",
  execution: "Execution",
};

const TH =
  "px-3 py-2 text-left text-[11px] font-medium uppercase tracking-wide text-ui-ink-3";
const TD = "px-3 py-2.5 align-top";

export const RequestsTable = ({
  rows,
  total,
}: {
  rows: DashboardRequest[];
  total: number;
}) => {
  const navigate = useNavigate();
  if (rows.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-ui-ink-3">
        No messages yet today. Start a chat and it shows up here.
      </p>
    );
  }
  return (
    <div className="-mx-4 overflow-x-auto sm:-mx-5">
      <table className="w-full min-w-[860px] border-collapse text-sm">
        <thead className="border-y border-ui-line bg-ui-sunken/60">
          <tr>
            <th className={cn(TH, "pl-4 sm:pl-5")}>Time</th>
            <th className={TH}>Message</th>
            <th className={TH}>Mode</th>
            <th className={cn(TH, "text-right")}>Took</th>
            <th className={cn(TH, "text-right")}>Tokens</th>
            <th className={cn(TH, "text-right")} title="Model calls — one per tool round">
              Calls
            </th>
            <th className={TH}>Tools</th>
            <th className={cn(TH, "pr-4 sm:pr-5")}>Model</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-ui-line">
          {rows.map((r) => {
            const intent = r.intent ? INTENT_BY_ID[r.intent] : undefined;
            return (
              <tr
                key={r.id}
                onClick={() => navigate(`/agent/autobot/${r.thread_id}`)}
                className="group cursor-pointer transition-colors hover:bg-ui-hover/60"
              >
                <td className={cn(TD, "whitespace-nowrap pl-4 tabular-nums text-ui-ink-3 sm:pl-5")}>
                  {formatClock(r.created_at)}
                </td>
                <td className={cn(TD, "max-w-[320px]")}>
                  <div className="flex items-start gap-1.5">
                    <span className="line-clamp-2 text-ui-ink" title={r.message}>
                      {r.message || <span className="text-ui-ink-3">(empty)</span>}
                    </span>
                    <ArrowUpRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ui-ink-3 opacity-0 transition-opacity group-hover:opacity-100" />
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5">
                    {intent && <Pill tone="accent">/{intent.label}</Pill>}
                    {r.thread_title && (
                      <span className="truncate text-[11px] text-ui-ink-3">
                        {r.thread_title}
                      </span>
                    )}
                    {!r.answered && (
                      <Pill tone="bad" title="This message ended without a reply (an error, a stop, or still running).">
                        <AlertTriangle className="h-3 w-3" />
                        No reply
                      </Pill>
                    )}
                  </div>
                </td>
                <td className={cn(TD, "whitespace-nowrap text-ui-ink-2")}>
                  {r.mode ? MODE_LABEL[r.mode] : <span className="text-ui-ink-3">—</span>}
                </td>
                <td className={cn(TD, "whitespace-nowrap text-right tabular-nums text-ui-ink-2")}>
                  {formatDuration(r.duration_seconds)}
                </td>
                <td
                  className={cn(TD, "whitespace-nowrap text-right tabular-nums text-ui-ink")}
                  title={`Prompt ${formatNumber(r.prompt_tokens)} · Completion ${formatNumber(r.completion_tokens)}`}
                >
                  {compactNumber(r.total_tokens)}
                </td>
                <td className={cn(TD, "text-right tabular-nums text-ui-ink-2")}>
                  {r.model_calls}
                </td>
                <td className={cn(TD, "max-w-[260px]")}>
                  {r.tools.length === 0 ? (
                    <span className="text-ui-ink-3">—</span>
                  ) : (
                    <div className="flex flex-wrap gap-1">
                      {r.tools.map((t) => (
                        <Pill
                          key={t.name}
                          tone={t.errors ? "bad" : "neutral"}
                          title={`${t.name}: ${t.count} call${t.count === 1 ? "" : "s"}${t.errors ? `, ${t.errors} failed` : ""}`}
                        >
                          {t.errors > 0 && <AlertTriangle className="h-3 w-3" />}
                          {toolLabel(t.name)}
                          {t.count > 1 && <span className="opacity-70">×{t.count}</span>}
                        </Pill>
                      ))}
                    </div>
                  )}
                </td>
                <td className={cn(TD, "pr-4 sm:pr-5")}>
                  <div className="max-w-[180px] truncate text-xs text-ui-ink-2" title={`${r.provider}/${r.model}`}>
                    {r.model || "—"}
                  </div>
                  <div className="text-[11px] text-ui-ink-3">
                    {r.is_byo ? "Personal" : "Free"}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {total > rows.length && (
        <p className="px-4 pt-3 text-xs text-ui-ink-3 sm:px-5">
          Showing the latest {rows.length} of {total} messages today.
        </p>
      )}
    </div>
  );
};

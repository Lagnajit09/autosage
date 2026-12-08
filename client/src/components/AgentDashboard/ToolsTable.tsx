/** Every tool Autobot ran in the window: how often, how often it failed,
 * how long it took and the tokens it accounts for. */

import type { DashboardToolStat } from "@/lib/api/autobot";
import { cn } from "@/lib/utils";

import { compactNumber, formatDuration, formatNumber, percent, toolLabel } from "./format";

const TH =
  "px-3 py-2 text-left text-[11px] font-medium uppercase tracking-wide text-ui-ink-3";
const TD = "px-3 py-2.5";

export const ToolsTable = ({ rows }: { rows: DashboardToolStat[] }) => {
  if (rows.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-ui-ink-3">
        No tools ran in this period.
      </p>
    );
  }
  const maxCalls = Math.max(...rows.map((r) => r.calls), 1);
  const anyEstimate = rows.some((r) => r.estimated);
  return (
    <div className="-mx-4 overflow-x-auto sm:-mx-5">
      <table className="w-full min-w-[640px] border-collapse text-sm">
        <thead className="border-y border-ui-line bg-ui-sunken/60">
          <tr>
            <th className={cn(TH, "pl-4 sm:pl-5")}>Tool</th>
            <th className={cn(TH, "w-[30%]")}>Calls</th>
            <th className={cn(TH, "text-right")}>Failed</th>
            <th className={cn(TH, "text-right")} title="Average time from the model's request to the tool's result">
              Avg time
            </th>
            <th className={cn(TH, "text-right")} title="Tokens the results added to the prompt">
              Result tokens
            </th>
            <th
              className={cn(TH, "pr-4 text-right sm:pr-5")}
              title="Tokens of the model calls that chose this tool, split evenly between the tools each call asked for"
            >
              Call tokens
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-ui-line">
          {rows.map((r) => (
            <tr key={r.name} className="transition-colors hover:bg-ui-hover/60">
              <td className={cn(TD, "pl-4 sm:pl-5")}>
                <div className="font-medium text-ui-ink">{toolLabel(r.name)}</div>
                <div className="font-mono text-xs text-ui-ink-3">{r.name}</div>
              </td>
              <td className={TD}>
                <div className="flex items-center gap-2" title={`${formatNumber(r.calls)} calls`}>
                  <div className="h-1.5 flex-1 rounded-full bg-ui-sunken">
                    <div
                      className="h-full rounded-full bg-ui-accent/80"
                      style={{ width: `${Math.max(2, (r.calls / maxCalls) * 100)}%` }}
                    />
                  </div>
                  <span className="w-10 shrink-0 text-right tabular-nums text-ui-ink">
                    {compactNumber(r.calls)}
                  </span>
                </div>
              </td>
              <td className={cn(TD, "text-right tabular-nums")}>
                {r.errors > 0 ? (
                  <span className="text-ui-bad" title={`${r.errors} of ${r.calls} failed`}>
                    {formatNumber(r.errors)}
                    <span className="ml-1 text-[11px] opacity-80">({percent(r.errors, r.calls)})</span>
                  </span>
                ) : (
                  <span className="text-ui-ink-3">0</span>
                )}
              </td>
              <td className={cn(TD, "text-right tabular-nums text-ui-ink-2")}>
                {formatDuration(r.avg_seconds)}
              </td>
              <td
                className={cn(TD, "text-right tabular-nums text-ui-ink-2")}
                title={`${formatNumber(r.result_tokens)} tokens${r.estimated ? " (partly estimated)" : ""}`}
              >
                {r.estimated && "~"}
                {compactNumber(r.result_tokens)}
              </td>
              <td
                className={cn(TD, "pr-4 text-right tabular-nums text-ui-ink-2 sm:pr-5")}
                title={`${formatNumber(r.round_tokens)} tokens`}
              >
                {compactNumber(r.round_tokens)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {anyEstimate && (
        <p className="px-4 pt-3 text-[11px] text-ui-ink-3 sm:px-5">
          ~ Some results are from before exact counting and are estimated from
          their length.
        </p>
      )}
    </div>
  );
};

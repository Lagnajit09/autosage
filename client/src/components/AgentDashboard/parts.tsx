/**
 * Building blocks for the Agent Dashboard, all on the `ui-*` theme tokens
 * (index.css) so light and dark come from one set of roles.
 *
 * Charts here are single-series magnitudes, so they use one hue (the brand
 * accent) — identity is always carried by the row label, never by colour.
 */

import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

import { compactNumber, formatNumber, percent } from "./format";

export const Panel = ({
  title,
  subtitle,
  actions,
  children,
  className,
  bodyClassName,
}: {
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) => (
  <section
    className={cn(
      "rounded-xl border border-ui-line bg-ui-panel",
      className,
    )}
  >
    <header className="flex flex-wrap items-start justify-between gap-2 px-4 pt-4 sm:px-5">
      <div className="min-w-0">
        <h2 className="text-sm font-semibold text-ui-ink">{title}</h2>
        {subtitle && (
          <p className="mt-0.5 text-xs leading-snug text-ui-ink-3">{subtitle}</p>
        )}
      </div>
      {actions}
    </header>
    <div className={cn("px-4 pb-4 pt-3 sm:px-5", bodyClassName)}>{children}</div>
  </section>
);

export const StatTile = ({
  label,
  value,
  exact,
  hint,
  icon,
}: {
  label: string;
  value: string;
  /** Full value shown on hover when `value` is abbreviated. */
  exact?: string;
  hint?: ReactNode;
  icon?: ReactNode;
}) => (
  <div className="rounded-xl border border-ui-line bg-ui-panel px-4 py-3.5">
    <div className="flex items-center gap-1.5 text-xs font-medium text-ui-ink-3">
      {icon}
      {label}
    </div>
    <div
      className="mt-1.5 text-2xl font-semibold tabular-nums tracking-tight text-ui-ink"
      title={exact}
    >
      {value}
    </div>
    {hint && (
      <div className="mt-1 text-[11px] leading-snug text-ui-ink-3">{hint}</div>
    )}
  </div>
);

export interface BarRow {
  key: string;
  label: ReactNode;
  value: number;
  /** Text after the bar; defaults to the compact value. */
  detail?: ReactNode;
  title?: string;
}

/** Ranked horizontal bars, one hue. The label carries identity. */
export const BarList = ({
  rows,
  empty,
}: {
  rows: BarRow[];
  empty: string;
}) => {
  if (rows.length === 0) {
    return <p className="py-2 text-sm text-ui-ink-3">{empty}</p>;
  }
  const max = Math.max(...rows.map((r) => r.value), 1);
  const total = rows.reduce((sum, r) => sum + r.value, 0);
  return (
    <ul className="space-y-2.5">
      {rows.map((r) => (
        <li
          key={r.key}
          className="group"
          title={r.title ?? `${formatNumber(r.value)} (${percent(r.value, total)})`}
        >
          <div className="flex items-baseline justify-between gap-3 text-xs">
            <span className="min-w-0 truncate text-ui-ink-2 group-hover:text-ui-ink">
              {r.label}
            </span>
            <span className="shrink-0 tabular-nums text-ui-ink-3">
              {r.detail ?? compactNumber(r.value)}
            </span>
          </div>
          <div className="mt-1 h-1.5 w-full rounded-full bg-ui-sunken">
            <div
              className="h-full rounded-full bg-ui-accent/80 transition-[width] group-hover:bg-ui-accent"
              style={{ width: `${Math.max(2, (r.value / max) * 100)}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
};

export interface SpanOption<T extends string> {
  value: T;
  label: string;
}

/** Segmented control for the time window. */
export const SpanPicker = <T extends string>({
  value,
  options,
  onChange,
}: {
  value: T;
  options: SpanOption<T>[];
  onChange: (value: T) => void;
}) => (
  <div
    role="radiogroup"
    aria-label="Time range"
    className="inline-flex rounded-lg border border-ui-line bg-ui-sunken p-0.5"
  >
    {options.map((o) => {
      const active = o.value === value;
      return (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={active}
          onClick={() => onChange(o.value)}
          className={cn(
            "rounded-md px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40",
            active
              ? "bg-ui-panel text-ui-ink shadow-sm"
              : "text-ui-ink-3 hover:text-ui-ink",
          )}
        >
          {o.label}
        </button>
      );
    })}
  </div>
);

/** Free-message allowance for today. Hidden when the cap is off. */
export const QuotaMeter = ({ used, limit }: { used: number; limit: number }) => {
  if (limit <= 0) return null;
  const pct = Math.min(100, Math.round((used / limit) * 100));
  const remaining = Math.max(0, limit - used);
  const state =
    pct >= 100
      ? { bar: "bg-ui-bad", text: "text-ui-bad", label: "Limit reached" }
      : pct >= 80
        ? { bar: "bg-ui-warn", text: "text-ui-warn", label: `${remaining} left` }
        : { bar: "bg-ui-ok", text: "text-ui-ink-3", label: `${remaining} left` };
  return (
    <div
      className="flex min-w-[220px] items-center gap-3 rounded-xl border border-ui-line bg-ui-panel px-3.5 py-2.5"
      title="Free messages today — shared by Autobot and SageCode. Resets at 00:00 UTC. Personal models don't count."
    >
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-2 text-xs">
          <span className="font-medium text-ui-ink-2">Free messages today</span>
          <span className={cn("tabular-nums", state.text)}>{state.label}</span>
        </div>
        <div className="mt-1.5 h-1.5 w-full rounded-full bg-ui-sunken">
          <div
            className={cn("h-full rounded-full transition-all", state.bar)}
            style={{ width: `${pct}%` }}
          />
        </div>
      </div>
      <span className="shrink-0 text-sm font-semibold tabular-nums text-ui-ink">
        {used}
        <span className="font-normal text-ui-ink-3">/{limit}</span>
      </span>
    </div>
  );
};

export const Pill = ({
  children,
  tone = "neutral",
  title,
}: {
  children: ReactNode;
  tone?: "neutral" | "accent" | "bad";
  title?: string;
}) => (
  <span
    title={title}
    className={cn(
      "inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium",
      tone === "accent" && "bg-ui-accent-soft text-ui-accent-ink",
      tone === "bad" && "bg-ui-bad/10 text-ui-bad",
      tone === "neutral" && "bg-ui-sunken text-ui-ink-2",
    )}
  >
    {children}
  </span>
);

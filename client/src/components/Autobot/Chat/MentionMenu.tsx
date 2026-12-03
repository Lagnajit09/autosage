/**
 * "@" menu above the chat composer: pick a workflow, script, server or
 * credential to point Autobot at.
 *
 * Presentational — ChatInput owns the open state, the query (text after
 * "@"), the kind filter and keyboard navigation, so focus never leaves the
 * textarea. Rows come from a capped server search (see mentions.ts).
 */

import { Check, ChevronRight, Loader2 } from "lucide-react";
import React from "react";

import {
  MAX_MENTIONS,
  MENTION_KINDS,
  MENTION_KIND_META,
  PER_KIND_ONE,
  sameMention,
  type Mention,
  type MentionKind,
  type MentionRow,
} from "./mentions";

interface MentionMenuProps {
  rows: MentionRow[];
  activeIndex: number;
  query: string;
  kind: MentionKind | null;
  loading: boolean;
  failed: boolean;
  /** False until the first answer arrives. */
  hasData: boolean;
  /** One-kind view: more matches than shown. */
  kindHasMore: boolean;
  picked: Mention[];
  onKind: (kind: MentionKind | null) => void;
  onHover: (index: number) => void;
  onSelect: (row: MentionRow) => void;
}

const kindOf = (row: MentionRow): MentionKind =>
  row.type === "item" ? row.mention.kind : row.kind;

/** Bold the part of `name` that matches the query. */
const Highlight = ({ name, query }: { name: string; query: string }) => {
  const q = query.trim().toLowerCase();
  const at = q ? name.toLowerCase().indexOf(q) : -1;
  if (at < 0) return <>{name}</>;
  return (
    <>
      {name.slice(0, at)}
      <span className="font-semibold text-purple-700 dark:text-purple-300">
        {name.slice(at, at + q.length)}
      </span>
      {name.slice(at + q.length)}
    </>
  );
};

const MentionMenu = ({
  rows,
  activeIndex,
  query,
  kind,
  loading,
  failed,
  hasData,
  kindHasMore,
  picked,
  onKind,
  onHover,
  onSelect,
}: MentionMenuProps) => {
  const activeRef = React.useRef<HTMLButtonElement | null>(null);

  React.useEffect(() => {
    activeRef.current?.scrollIntoView({ block: "nearest" });
  }, [activeIndex]);

  const atCap = picked.length >= MAX_MENTIONS;
  const tabs: Array<{ kind: MentionKind | null; label: string }> = [
    { kind: null, label: "All" },
    ...MENTION_KINDS.map((m) => ({ kind: m.kind, label: m.label })),
  ];

  let body: React.ReactNode;
  if (!hasData && loading) {
    body = (
      <p className="flex items-center gap-2 px-3 py-2 text-xs text-gray-500 dark:text-gray-400">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> Searching…
      </p>
    );
  } else if (failed && !hasData) {
    body = (
      <p className="px-3 py-2 text-xs text-gray-500 dark:text-gray-400">
        Couldn't search right now — keep typing to send it as text.
      </p>
    );
  } else if (rows.length === 0) {
    body = (
      <p className="px-3 py-2 text-xs text-gray-500 dark:text-gray-400">
        {query.trim()
          ? `Nothing matches “${query.trim()}”.`
          : kind
            ? `No ${MENTION_KIND_META[kind].label.toLowerCase()} yet.`
            : "Nothing to mention yet."}
      </p>
    );
  } else {
    body = rows.map((row, i) => {
      const active = i === activeIndex;
      const rowKind = kindOf(row);
      const showGroup = !kind && (i === 0 || kindOf(rows[i - 1]) !== rowKind);
      const meta = MENTION_KIND_META[rowKind];
      const Icon = meta.icon;

      if (row.type === "more") {
        return (
          <button
            key={`more-${row.kind}`}
            ref={active ? activeRef : undefined}
            type="button"
            role="option"
            aria-selected={active}
            onMouseDown={(e) => {
              e.preventDefault();
              onSelect(row);
            }}
            onMouseEnter={() => onHover(i)}
            className={`flex w-full items-center gap-2.5 px-3 py-1.5 text-left text-xs text-purple-700 transition-colors dark:text-purple-300 ${
              active ? "bg-purple-50 dark:bg-purple-900/30" : ""
            }`}
          >
            <span className="w-4" />
            <span className="flex-1">More {meta.label.toLowerCase()}…</span>
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
        );
      }

      const m = row.mention;
      const added = picked.some((p) => sameMention(p, m));
      const disabled = added || atCap;
      return (
        <React.Fragment key={`${m.kind}-${m.id}`}>
          {showGroup && (
            <p className="px-3 pb-0.5 pt-2 text-[11px] font-semibold text-gray-500 dark:text-gray-400">
              {meta.label}
            </p>
          )}
          <button
            ref={active ? activeRef : undefined}
            type="button"
            role="option"
            aria-selected={active}
            aria-disabled={disabled}
            disabled={disabled}
            onMouseDown={(e) => {
              e.preventDefault();
              if (!disabled) onSelect(row);
            }}
            onMouseEnter={() => onHover(i)}
            title={m.name}
            className={`flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition-colors ${
              active && !disabled ? "bg-purple-50 dark:bg-purple-900/30" : ""
            } ${disabled ? "cursor-default opacity-50" : "cursor-pointer"}`}
          >
            <Icon className="h-4 w-4 shrink-0 text-purple-500" />
            <span className="min-w-0 flex-1 truncate text-sm text-gray-900 dark:text-gray-100">
              <Highlight name={m.name} query={query} />
            </span>
            {m.vault && (
              <span className="max-w-[40%] shrink-0 truncate text-[11px] text-gray-500 dark:text-gray-400">
                {m.vault}
              </span>
            )}
            {added && <Check className="h-3.5 w-3.5 shrink-0 text-gray-400" />}
          </button>
        </React.Fragment>
      );
    });
  }

  return (
    <div
      data-mention-menu
      role="listbox"
      aria-label="Mention a workflow, script, server or credential"
      className="absolute bottom-full left-2 right-2 z-50 mb-2 overflow-hidden rounded-xl border border-gray-200 bg-white shadow-lg dark:border-gray-700 dark:bg-[#1f1f1f] sm:right-auto sm:w-96"
    >
      <div className="flex items-center gap-1 overflow-x-auto border-b border-gray-100 px-2 py-1.5 thin-scrollbar dark:border-gray-800">
        {tabs.map((t) => (
          <button
            key={t.label}
            type="button"
            onMouseDown={(e) => {
              e.preventDefault();
              onKind(t.kind);
            }}
            className={`shrink-0 rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
              kind === t.kind
                ? "bg-purple-600 text-white"
                : "text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800"
            }`}
          >
            {t.label}
          </button>
        ))}
        {loading && hasData && (
          <Loader2 className="ml-auto h-3.5 w-3.5 shrink-0 animate-spin text-gray-400" />
        )}
      </div>
      <div className="max-h-72 overflow-y-auto py-1 thin-scrollbar">{body}</div>
      {(atCap || (kind && kindHasMore)) && (
        <p className="border-t border-gray-100 px-3 py-1.5 text-[11px] text-gray-500 dark:border-gray-800 dark:text-gray-400">
          {atCap
            ? `Up to ${MAX_MENTIONS} mentions per message.`
            : `Showing the first ${PER_KIND_ONE} — keep typing to narrow.`}
        </p>
      )}
    </div>
  );
};

export default MentionMenu;

/** A mention in the composer (with ×) or inside a sent message. */
export const MentionChip = ({
  mention,
  onRemove,
}: {
  mention: Mention;
  onRemove?: () => void;
}) => {
  const Icon = MENTION_KIND_META[mention.kind].icon;
  return (
    <span
      title={
        mention.vault
          ? `${MENTION_KIND_META[mention.kind].singular} in ${mention.vault}`
          : MENTION_KIND_META[mention.kind].singular
      }
      className="inline-flex max-w-full items-center gap-1 rounded-md bg-sky-100 px-1.5 py-0.5 align-baseline text-[0.85em] font-medium text-sky-900 dark:bg-sky-900/40 dark:text-sky-100"
    >
      <Icon className="h-3 w-3 shrink-0" />
      <span className="truncate">{mention.name}</span>
      {onRemove && (
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Remove @${mention.name}`}
          className="ml-0.5 rounded px-1 leading-none hover:bg-sky-200 dark:hover:bg-sky-800/60"
        >
          ×
        </button>
      )}
    </span>
  );
};

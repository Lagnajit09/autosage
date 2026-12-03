/**
 * Composer "@" mentions — point Autobot at a specific workflow, script,
 * server or credential, so it can use the id directly instead of listing.
 *
 * The picker never loads a full list (a Pro library can hold thousands):
 *   • Server-side search — Django `/api/autobot/mentions/` returns ids +
 *     names only, at most `limit` rows per kind plus a `more` flag.
 *   • Empty query = the most recently changed items; names starting with the
 *     query rank first.
 *   • "All" shows a few per kind; "More workflows…" (or a kind tab) shows up
 *     to 20 of one kind; past that, keep typing to narrow.
 *   • Debounced, stale requests aborted, and answers cached for the life of
 *     one open menu — a longer query is filtered locally when the shorter
 *     one already came back complete, so most keystrokes make no request.
 *
 * Mentions are hints. Autobot shows them to the model as data; every tool
 * call is still checked against the user in Django.
 */

import { useEffect, useRef, useState } from "react";
import { FileCode2, KeyRound, Server, Workflow, type LucideIcon } from "lucide-react";

import { API_BASE_URL } from "@/lib/api-client";

export type MentionKind = "workflow" | "script" | "server" | "credential";

export interface Mention {
  kind: MentionKind;
  id: string;
  name: string;
  /** Servers / credentials: the vault they belong to. */
  vault_id?: string;
  vault?: string;
  /** Servers: their default credential. */
  credential_id?: string;
}

export interface MentionKindMeta {
  kind: MentionKind;
  label: string;
  singular: string;
  icon: LucideIcon;
}

export const MENTION_KINDS: MentionKindMeta[] = [
  { kind: "workflow", label: "Workflows", singular: "workflow", icon: Workflow },
  { kind: "script", label: "Scripts", singular: "script", icon: FileCode2 },
  { kind: "server", label: "Servers", singular: "server", icon: Server },
  { kind: "credential", label: "Credentials", singular: "credential", icon: KeyRound },
];

export const MENTION_KIND_META: Record<MentionKind, MentionKindMeta> =
  Object.fromEntries(MENTION_KINDS.map((m) => [m.kind, m])) as Record<
    MentionKind,
    MentionKindMeta
  >;

/** Mirrors autobot `llm/mentions.py::MAX_MENTIONS` (and Django). */
export const MAX_MENTIONS = 8;
/** Rows per kind in the "All" view / in a single-kind view. */
export const PER_KIND_ALL = 5;
export const PER_KIND_ONE = 20;
/** Past this the "@…" text is a sentence, not a search. */
export const MAX_MENTION_QUERY = 40;

const DEBOUNCE_MS = 150;

export interface MentionResults {
  results: Partial<Record<MentionKind, Mention[]>>;
  more: Partial<Record<MentionKind, boolean>>;
}

export const sameMention = (a: Mention, b: Mention) =>
  a.kind === b.kind && a.id === b.id;

/**
 * Raw fetch, not `apiRequest`: a throttled or failed search while typing
 * must not send the user to the full-page /limit-exceeded or /server-error
 * routes — the menu just shows "couldn't search".
 */
const fetchMentions = async (
  token: string,
  query: string,
  kind: MentionKind | null,
  signal: AbortSignal,
): Promise<MentionResults> => {
  const params = new URLSearchParams({
    q: query,
    limit: String(kind ? PER_KIND_ONE : PER_KIND_ALL),
  });
  if (kind) params.set("kind", kind);
  const isJWT = token.split(".").length === 3;
  const res = await fetch(
    `${API_BASE_URL}/api/autobot/mentions/?${params.toString()}`,
    {
      headers: { Authorization: isJWT ? `Bearer ${token}` : token },
      signal,
    },
  );
  if (!res.ok) throw new Error(`mention search failed (${res.status})`);
  const body = await res.json();
  const data = body?.data ?? {};
  // Rows come grouped by kind without a `kind` field of their own; stamp it
  // here (only for kinds we know) so every Mention downstream carries one.
  const results: MentionResults["results"] = {};
  const raw = (data.results ?? {}) as Record<string, unknown>;
  for (const meta of MENTION_KINDS) {
    const rows = raw[meta.kind];
    if (!Array.isArray(rows)) continue;
    results[meta.kind] = rows
      .filter(
        (r): r is Omit<Mention, "kind"> =>
          !!r && typeof r.id === "string" && typeof r.name === "string",
      )
      .map((r) => ({ ...r, kind: meta.kind }));
  }
  return {
    results,
    more: (data.more ?? {}) as MentionResults["more"],
  };
};

const rank = (name: string, q: string) =>
  name.toLowerCase().startsWith(q) ? 0 : 1;

/** Narrow a complete answer for a shorter query, the way the server would. */
const narrowLocally = (base: MentionResults, query: string): MentionResults => {
  const q = query.toLowerCase();
  const results: MentionResults["results"] = {};
  for (const [kind, rows] of Object.entries(base.results)) {
    // Stable sort keeps the server's recency order within each rank.
    results[kind as MentionKind] = (rows ?? [])
      .filter((r) => r.name.toLowerCase().includes(q))
      .sort((a, b) => rank(a.name, q) - rank(b.name, q));
  }
  return { results, more: {} };
};

const cacheKey = (kind: MentionKind | null, q: string) =>
  `${kind ?? "*"}|${q.toLowerCase()}`;

const isComplete = (r: MentionResults) =>
  !Object.values(r.more).some(Boolean);

export interface MentionSearchState {
  data: MentionResults | null;
  loading: boolean;
  failed: boolean;
}

/**
 * Search while the "@" menu is open. The cache lives for one open menu
 * (reset on close), so a workflow Autobot just created shows up the next
 * time the menu opens.
 */
export const useMentionSearch = (
  open: boolean,
  query: string,
  kind: MentionKind | null,
  getToken: () => Promise<string | null>,
): MentionSearchState => {
  const cache = useRef(new Map<string, MentionResults>());
  // A ref, so a new getToken identity can never re-fire the search.
  const tokenRef = useRef(getToken);
  tokenRef.current = getToken;
  const [state, setState] = useState<MentionSearchState>({
    data: null,
    loading: false,
    failed: false,
  });

  useEffect(() => {
    if (!open) {
      cache.current.clear();
      setState({ data: null, loading: false, failed: false });
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const q = query.trim();
    const hit = cache.current.get(cacheKey(kind, q));
    if (hit) {
      setState({ data: hit, loading: false, failed: false });
      return;
    }
    // A shorter query of the same view that came back complete already
    // holds every match.
    for (let n = q.length - 1; n >= 0; n -= 1) {
      const shorter = cache.current.get(cacheKey(kind, q.slice(0, n)));
      if (shorter && isComplete(shorter)) {
        const local = narrowLocally(shorter, q);
        cache.current.set(cacheKey(kind, q), local);
        setState({ data: local, loading: false, failed: false });
        return;
      }
    }

    const controller = new AbortController();
    setState((s) => ({ ...s, loading: true, failed: false }));
    // The first open (empty query) answers at once; typing is debounced.
    const timer = setTimeout(
      async () => {
        try {
          const token = await tokenRef.current();
          if (!token) throw new Error("not signed in");
          const data = await fetchMentions(token, q, kind, controller.signal);
          cache.current.set(cacheKey(kind, q), data);
          setState({ data, loading: false, failed: false });
        } catch {
          if (controller.signal.aborted) return;
          setState((s) => ({ ...s, loading: false, failed: true }));
        }
      },
      q ? DEBOUNCE_MS : 0,
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [open, query, kind]);

  return state;
};

/** A row of the menu: a resource, or "More <kind>…" (opens that kind). */
export type MentionRow =
  | { type: "item"; mention: Mention }
  | { type: "more"; kind: MentionKind };

/** Rows in display order: grouped by kind, a "More" row where there's more. */
export const mentionRows = (
  data: MentionResults | null,
  kind: MentionKind | null,
): MentionRow[] => {
  if (!data) return [];
  const rows: MentionRow[] = [];
  for (const meta of MENTION_KINDS) {
    if (kind && meta.kind !== kind) continue;
    const items = data.results[meta.kind] ?? [];
    for (const mention of items) rows.push({ type: "item", mention });
    // In a single-kind view there's nowhere further to drill — the footer
    // asks for a longer query instead.
    if (!kind && data.more[meta.kind]) rows.push({ type: "more", kind: meta.kind });
  }
  return rows;
};

/** Can this row be picked now (not already added, under the cap)? */
export const isRowSelectable = (
  row: MentionRow | undefined,
  picked: Mention[],
) => {
  if (!row) return false;
  if (row.type === "more") return true;
  if (picked.some((p) => sameMention(p, row.mention))) return false;
  return picked.length < MAX_MENTIONS;
};

/** Mentions whose "@Name" is still in the text (deleting the text drops it). */
export const mentionsInText = (text: string, mentions: Mention[]) =>
  mentions.filter((m) => text.includes(`@${m.name}`));

/** Split text into plain parts and "@Name" mention parts, for display. */
export const splitMentions = (
  text: string,
  mentions: Mention[],
): Array<string | Mention> => {
  // Longest names first, so "@web-10" isn't read as "@web-1" + "0".
  const sorted = [...mentions].sort((a, b) => b.name.length - a.name.length);
  const out: Array<string | Mention> = [];
  let rest = text;
  while (rest) {
    let best: { at: number; m: Mention } | null = null;
    for (const m of sorted) {
      const at = rest.indexOf(`@${m.name}`);
      if (at >= 0 && (!best || at < best.at)) best = { at, m };
    }
    if (!best) {
      out.push(rest);
      break;
    }
    if (best.at > 0) out.push(rest.slice(0, best.at));
    out.push(best.m);
    rest = rest.slice(best.at + best.m.name.length + 1);
  }
  return out;
};

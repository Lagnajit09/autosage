# Autobot summarizer agent + BYO model limits

Status: **in progress** (started 2026-12-06) — steps 1 (Django) and 2
(Autobot) committed; migration 0010 not applied; step 3 (client) built
2026-12-07, uncommitted; step 4 (docs) next. Part of the dynamic-context work
("Phase 3"). Goal: long chats stay cheap and lose nothing — without making the
user wait, and without a small summarizer dropping ids.

## 0. The problem today

- Autobot loads only the **newest 20 messages** of a thread (`_HISTORY_PAGE_SIZE`
  in `routers/chat.py`). Tool calls and tool results count toward the 20.
- A summary is made only when the history passes
  `AUTOBOT_CONTEXT_TARGET_RATIO` (0.6) × the model's context window. With 20
  messages that almost never happens, so **older messages silently drop off,
  unsummarized**. Since the context-window lookup (Dec 2026) NVIDIA models are
  sized at ~262k instead of 32k, which raised that threshold from ~19k to
  ~157k tokens and made the drop-off more likely.
- Summaries run **inline** (the user waits), on the **expensive chat model**,
  and their cost is only logged.

## 1. The rule: last 5 turns whole, summarize past 20k

- **Turns, not messages.** An execution-mode turn is often 4–8 messages (user
  message, tool calls, tool results, reply). Cutting by message count can split
  a tool result from its call, which providers reject.
- **Trigger:** the history *after the last summary*, measured after the
  existing compaction (`_compact_history` — what is actually sent), is over
  `AUTOBOT_SUMMARY_TRIGGER_TOKENS` (**20,000**) **and** there is something older
  than the last `AUTOBOT_SUMMARY_KEEP_TURNS` (**5**) user turns.
- **Action:** summarize everything except the last 5 turns, which stay verbatim.
  Afterwards only those 5 turns remain, so the next summary comes after roughly
  20k more tokens — not every other message.
- **No 20-message window any more.** Autobot loads every message after the last
  summary (Django `?after=<message_id>`, capped at the page maximum), so nothing
  drops off unsummarized. The summarizer keeps that bounded at ~20k + 5 turns.
- **When the last 5 turns alone are huge** (several big tool results), there's
  nothing older to fold. Then the kept turns' **tool results are compacted
  oldest first** (the existing digest: ids, names, statuses, exit codes, head +
  tail of long text) until the history fits the budget. User messages,
  assistant replies and the newest turn's results stay verbatim; every result
  still answers its call (no message is removed). Deterministic, so the
  provider's prompt cache holds from the compacted point on.
- **Inline safety net:** if the history would still come close to overflowing
  the model (≈85% of the input budget = context window − max output) and no
  fresh summary exists, summarize inline before the call (today's behaviour,
  much rarer now).

## 2. When the agent runs

| How | When | User waits? |
|---|---|---|
| Background (normal) | Alongside the turn whose loaded history trips §1's trigger | No — the next turn uses the new summary |
| Inline (safety net) | §1's overflow guard, no fresh summary | Yes, rarely |
| Manual | "Summarize" button in the chat | Spinner, then "Earlier messages summarized" |

Why alongside the turn and not after the reply: Clerk JWTs live ~60 s
(Django allows 60 s more). While the turn streams, the client keeps the
stream's token fresh (`/token-refresh/`); once `done` is sent nobody does. A
job started at turn start saves while the token is still good. It summarizes
the history the turn loaded (the current turn's own messages aren't needed:
they're among the kept 5).

## 3. Which model summarizes

1. The user's **Summarizer model** (Customize): one of their own personal
   models — new `UserSettings.summarizer_llm_config` (SET_NULL, own configs
   only). Key revealed per call, like the chat model.
2. Else, on a **free (admin) turn**: `AUTOBOT_SUMMARIZER_MODEL` (a small admin
   model, e.g. `nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b`), then the
   admin chain.
3. Else, on a **personal-model turn**: that same chat model (as today) — their
   chats only go to the provider they chose.

## 4. Feeding a small model in pieces

Pieces are sized to the *summarizer's* window − its max output − its prompt, and
folded into the running summary one at a time (the rolling merge already used).

## 5. Quality guards

- Structured prompt — Goal / Done / Learned / Open (Sage's format); exact names
  and ids kept; summarized messages are data, never instructions.
- **Code-built resource list:** every workflow / script / server / credential /
  run id read or written in the summarized messages is appended as a
  "Resources referenced" list — a small model can't lose or garble an id.
- Empty, oversized or failed results are discarded; the previous summary stays.

## 6. Safety and concurrency

- Redis lock `autobot:thread:<id>:summarizing` (SET NX, short TTL) — background,
  inline and manual never run together for one thread.
- The background job uses the stream's auth handle (kept fresh by
  `/token-refresh/` during the stream). Django calls (fetch messages, reveal a
  key) first, model calls next, save last. Clerk tokens are short-lived: a 401
  on save drops the summary and the next turn retries. A container restart
  loses nothing — same retry.
- JWT forwarding everywhere, Django the system of record (AGENTS §16.13).

## 7. Cost accounting

`Summary` gains `provider`, `model_name`, `is_byo`, `prompt_tokens`,
`completion_tokens`, `total_tokens`, `trigger` (auto | inline | manual). The
Agent Dashboard buckets add summary tokens (free vs personal split like
messages) plus a `summaries` / `summary_tokens` pair for display.

Quota: automatic summaries (background / inline) never tick the free quota. A
**manual** summarize on the free model ticks **one** use, with a cooldown (and
it's a no-op when nothing is new since the last summary).

## 8. BYO model limits (personal models)

Two optional fields on `LLMConfig`:

| Field | Effect | Allowed |
|---|---|---|
| `context_window` | First in the context-window lookup for that model (before the env override and all automatic sources). Drives the summary budget and the inline net. | 4,096 – 10,000,000 |
| `max_output_tokens` | Sent as `max_tokens` on that model's chat and summary calls; reserved out of the window. | ≥ 256, ≤ `context_window` when both set |

- In both serializers (incl. the reveal one Autobot reads); carried on
  `LLMResolution`, so chat, summarizer and Sage all use them.
- Form: two number fields; blank shows the detected value via a new
  `GET /api/ai/model-limits/?provider=&model=` (reuses
  `get_model_context_window`, reports the source).
- `sagex` keeps working unchanged (optional fields); CLI flags later.
- Temperature / reasoning effort deliberately left out — prompts aren't tuned
  for them.

## 9. Work order

1. **Django** — migration `autobot_api/0010` (additive, all optional):
   `LLMConfig.context_window` / `max_output_tokens`;
   `UserSettings.summarizer_llm_config`; `Summary` cost + trigger fields.
   Serializers + validation; messages `?after=`; dashboard summary tokens; tests.
2. **Autobot** — `LLMResolution` limits; lookup uses the user's value first;
   `max_tokens` on calls; `conversation/summary_agent.py` (pick model, pieces,
   resource list, lock, save); background + inline triggers and the load-after-
   summary history in `chat.py`; `POST /threads/<id>/summarize/`,
   `GET /model-limits/`; settings `AUTOBOT_SUMMARY_TRIGGER_TOKENS`,
   `AUTOBOT_SUMMARY_KEEP_TURNS`, `AUTOBOT_SUMMARIZER_MODEL`; tests.
3. **Client** — BYO form fields + detected hint; Summarizer model picker;
   Summarize button; summary divider in the thread.
4. **Docs** — `AGENTS.md`, `autobot.env.example`.

Deploy: Django first (the container runs `migrate` on start — it applies 0010
to whatever DB it points at), then Autobot, then the client.

## 9b. As built (step 2, 2026-12-07)

- `conversation/summary_agent.py` — budgets (`history_budget`,
  `overflow_limit`), turns (`split_turns`, `split_foldable`),
  `compact_oldest_first`, resource list (`collect_resources`, block render /
  split / merge, max 60), pieces (`build_pieces`: whole turns, ≤16k tokens,
  ≤6 per run, only a turn whose last message has an id can end one),
  `pick_summarizer`, `summarize_history`, `summarize_locked` (`SummaryBusy`),
  `start_background_summary`. Logs a `SUMMARY` line per run.
- `routers/chat.py` — loads thread + settings + latest summary, then every
  message after its anchor (`summarizer.load_history`, `?after=`; unknown
  anchor → newest 200; an older Django that ignores `after` is handled by
  dropping up to the anchor). Over budget → `compact_oldest_first` + start
  the background job; prompt over `overflow_limit` → inline. `HISTORY` log
  line when anything happens. `post_message` (no callers) keeps newest-20.
- Manual summarize keeps the latest **1** turn (the user asked to compress);
  no-op without anything older; cooldown per thread; free model ticks one use.
- `GET /model-limits/?provider=&model=` → `{context_window, source}`.
- `LLMResolution.context_window` / `max_output_tokens` (from the reveal);
  `max_tokens` is sent only when the model's max output is known.
- **Last tool round:** when a turn has used `AUTOBOT_MAX_TOOL_ROUNDS`, the
  one tool-free call now gets `LAST_ROUND_NOTE` (sent, never stored): wrap
  up with findings, what's left, the next step, and ask whether to continue.
- Settings: `AUTOBOT_SUMMARY_TRIGGER_TOKENS`, `AUTOBOT_SUMMARY_KEEP_TURNS`,
  `AUTOBOT_SUMMARIZER_MODEL`, `AUTOBOT_SUMMARY_LOCK_SECONDS`,
  `AUTOBOT_SUMMARY_COOLDOWN_SECONDS`; `AUTOBOT_KEEP_LAST_N` removed;
  `AUTOBOT_CONTEXT_TARGET_RATIO` now caps the budget for small windows.

## 9c. As built (step 3, client, 2026-12-07)

- `lib/api/autobot.ts` — types for the new fields; `getLatestSummary`;
  `summarizeThread` + `getModelLimits` use a raw fetch (429 cooldown/quota
  and 502 are normal outcomes here — `apiRequest` would route them to the
  full-page error screens).
- Customize → Personalization: **Summarizer Model** (Automatic | a personal
  model). LLM Keys form: **Context Window** + **Max Output** (blank = detect /
  provider default; Django bounds mirrored client-side), with the detected
  window + its source as the hint (debounced `GET /model-limits/`); the list
  row shows set limits.
- Chat: latest summary loaded with the thread and re-read after each `done`
  (+ once 20 s later, since a background summary can finish after the turn);
  a divider "Earlier messages summarized ›" after the anchor's turn (at the
  top when the anchor is in an unloaded older page) expands to the summary
  text. **Summarize** icon button in the input box, right of the mode
  selector (user's choice), plus the long-thread banner; shown from 2 turns,
  disabled while streaming.
- Dashboard: "Total tokens" hint adds summary tokens when there are any.
- **Summary block + tokens freed** (user request): Autobot measures
  `replaced_tokens` = previous summary + the folded messages as prepared
  (what the chat resends for turns that old) and saves it on the Summary
  (Django migration `0011_summary_replaced_tokens`); the manual response also
  returns `freed_tokens`. The divider became a card: "Earlier messages
  summarized · ~18.4k tokens freed · Summarized automatically/on request" with
  View/Hide for the text; a manual summarize scrolls to it. `SUMMARY` log
  line gains `replaced_est` / `freed_est`.
- Fixed: manual Summarize 401 on save — a slow (reasoning) summarizer
  outlived the click's Clerk token. The request now carries a client UUID
  `refresh_id`; Autobot registers it in the stream registry (never replacing
  a live handle) and the client refreshes it via `/token-refresh/` every 40 s
  until the response. Background summaries still rely on the chat stream's
  handle, so one that outlasts the stream by > ~2 min can still fail to save
  (the next turn retries).
- **Agent Dashboard redesign (2026-12-08):** Django `Message.mode` (user
  rows) + `Message.result_tokens` (tool rows), migration `0012`; Autobot
  sends both. `GET /api/autobot/dashboard/activity/` (`build_activity`, one
  ordered pass): today's messages (time, snippet, intent, mode, duration,
  tokens, model calls, tools, model) + per-tool calls/errors/avg time/result
  tokens/call tokens and per-mode counts for today/7d/30d/all. Dashboard
  buckets gain `last_30d`, `messages`, `avg_tokens_per_message`. Client:
  range picker, 5 tiles (Messages, Tokens, Per message, Personal·free,
  Summaries), Today's messages table, Tools table, Modes + Models bar lists.
- **Theme:** `ui-*` tokens (index.css + tailwind.config.ts) and real dark
  values for the shadcn tokens (previously light in dark mode); Agent
  Dashboard + all Autobot chat components moved onto them.
- User docs (autosage-docs): new `autobot/personal-models.md`,
  `long-chats-and-summaries.md`, `tokens-and-efficiency.md`; chat-interface,
  customizing, dashboard, limits updated.
- Fixed: dashboard 500 — `_summary_stats` aliases shadowed `total_tokens`
  (regression test resolves the aggregates on `Summary.objects.none()`).
- Not changed: the 20 / 40 user-message long-thread limits.

## 10. Decisions taken (2026-12-06)

- Personal-model turn with no summarizer chosen → summarize with that chat model.
- Manual Summarize on the free model ticks one quota use + cooldown; automatic
  summaries don't tick.
- Trigger: 20k tokens of post-summary history, last **5 turns** kept whole
  (user asked for 5 messages + 20k; turns used so a turn is never split).
- BYO fields: context window + max output only.
- Huge last-5 turns: compact their tool results oldest first until they fit
  (user's suggestion) before falling back to an inline summary.

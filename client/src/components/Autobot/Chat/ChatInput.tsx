import { ListCollapse, Loader2, Send } from "lucide-react";
import React, { useState } from "react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useLoading } from "@/contexts/loading/loading-context";
import { useAuth } from "@clerk/clerk-react";
import { useParams } from "react-router-dom";
import InputTypeGroup, { type ChatMode } from "./InputTypeGroup";
import IntentMenu, { IntentChip } from "./IntentMenu";
import MentionMenu, { MentionChip } from "./MentionMenu";
import {
  INTENT_BY_ID,
  intentAvailability,
  matchIntents,
  type ComposerIntent,
  type IntentId,
} from "./intents";
import {
  MAX_MENTION_QUERY,
  isRowSelectable,
  mentionRows,
  mentionsInText,
  sameMention,
  splitMentions,
  useMentionSearch,
  type Mention,
  type MentionKind,
  type MentionRow,
} from "./mentions";

/** What a message carries besides its text. */
export interface ComposerExtras {
  /** "/" menu pick. */
  intent?: IntentId;
  /** "@" picks still present in the text. */
  mentions?: Mention[];
}

type Props = {
  handleSubmit: (
    e: React.FormEvent,
    value: string,
    extras: ComposerExtras,
  ) => void;
  /** Parent gates input during an in-flight stream — sending twice would
   * race two SSE streams against one thread. */
  disabled?: boolean;
  placeholder?: string;
  mode?: ChatMode;
  onModeChange?: (mode: ChatMode) => void;
  /** Execution mode is BYO-only (AD-B3b); unlocks the mode option. */
  executionEnabled?: boolean;
  /** Prefill the composer without sending. Bump `nonce` to re-apply the same
   * text (e.g. clicking a history row twice). */
  seed?: { text: string; nonce: number };
  /** "Summarize earlier messages" — the button shows only when set. */
  onSummarize?: () => void;
  summarizing?: boolean;
};

/** Shared by the textarea and its coloured backdrop — they must match. */
const COMPOSER_TEXT_STYLE: React.CSSProperties = {
  fontSize: "16px",
  lineHeight: "1.6",
  fontFamily:
    '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
};

const MODE_PLACEHOLDERS: Record<ChatMode, string> = {
  research: "Ask about your scripts, workflows, or vault… (/ actions, @ mention)",
  generation: "Describe a script or workflow to create… (/ actions, @ mention)",
  execution:
    "Ask me to run, watch, or investigate a workflow… (/ actions, @ mention)",
};

// "/" or "@" counts as a menu trigger at the start or after whitespace —
// not inside "a/b", an email address or a path.
const typedTrigger = (value: string, cursorPos: number, char: string) =>
  value[cursorPos - 1] === char &&
  (cursorPos === 1 || /\s/.test(value[cursorPos - 2] ?? ""));

// The "/" filter text stays short; past this it's a message, not a search.
const MAX_QUERY_CHARS = 30;

const ChatInput = ({
  handleSubmit,
  disabled = false,
  placeholder,
  mode = "research",
  onModeChange,
  executionEnabled = false,
  seed,
  onSummarize,
  summarizing = false,
}: Props) => {
  const { id } = useParams();
  const { isLoading } = useLoading();
  // Effective disabled = either the parent gating (streaming) or the
  // global route-loading flag. Both should block input.
  const isDisabled = disabled || isLoading;
  const [inputValue, setInputValue] = useState("");

  // "/" menu: open while the caret sits after a "/" typed at the start of
  // the input or after whitespace; the text after it filters the list.
  const [intentId, setIntentId] = useState<IntentId | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [slashIndex, setSlashIndex] = useState(-1);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);

  // "@" menu: same trigger rule; the text after "@" is a server search.
  const { getToken } = useAuth();
  const [mentions, setMentions] = useState<Mention[]>([]);
  const [mentionOpen, setMentionOpen] = useState(false);
  const [atIndex, setAtIndex] = useState(-1);
  const [mentionQuery, setMentionQuery] = useState("");
  const [mentionKind, setMentionKind] = useState<MentionKind | null>(null);
  const [mentionActive, setMentionActive] = useState(0);
  const search = useMentionSearch(
    mentionOpen && !isDisabled,
    mentionQuery,
    mentionKind,
    getToken,
  );
  const rows = React.useMemo(
    () => mentionRows(search.data, mentionKind),
    [search.data, mentionKind],
  );
  const rowSelectable = React.useCallback(
    (i: number) => isRowSelectable(rows[i], mentions),
    [rows, mentions],
  );

  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  // Coloured copy of the text drawn behind the (transparent-text) textarea,
  // so "@Name" mentions can have their own colour.
  const backdropRef = React.useRef<HTMLDivElement | null>(null);
  const maxHeightPx = 160;

  const syncBackdrop = React.useCallback(() => {
    const el = textareaRef.current;
    const bd = backdropRef.current;
    if (!el || !bd) return;
    // Same scrollbar = same wrap width; same scrollTop = same lines in view.
    bd.style.overflowY = el.style.overflowY;
    bd.scrollTop = el.scrollTop;
  }, []);

  const intent = intentId ? INTENT_BY_ID[intentId] : null;
  const items = React.useMemo(() => matchIntents(query), [query]);
  const selectable = React.useCallback(
    (i: number) =>
      !!items[i] &&
      intentAvailability(items[i], mode, executionEnabled).kind !== "locked",
    [items, mode, executionEnabled],
  );

  const handleAutoResize = React.useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const newHeight = Math.min(el.scrollHeight, maxHeightPx);
    el.style.height = `${newHeight}px`;
    el.style.overflowY = el.scrollHeight > maxHeightPx ? "auto" : "hidden";
    syncBackdrop();
  }, [syncBackdrop]);

  const closeMenu = React.useCallback(() => {
    setMenuOpen(false);
    setSlashIndex(-1);
    setQuery("");
  }, []);

  const closeMentionMenu = React.useCallback(() => {
    setMentionOpen(false);
    setAtIndex(-1);
    setMentionQuery("");
    setMentionKind(null);
  }, []);

  // New results → highlight the first pickable row.
  React.useEffect(() => {
    const i = rows.findIndex((r) => isRowSelectable(r, mentions));
    setMentionActive(i < 0 ? 0 : i);
    // Only when the rows change — not on every pick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows]);

  // A mention whose "@Name" was deleted from the text is dropped too.
  React.useEffect(() => {
    setMentions((prev) => {
      const kept = mentionsInText(inputValue, prev);
      return kept.length === prev.length ? prev : kept;
    });
  }, [inputValue]);

  const firstSelectable = React.useCallback(
    (list: ComposerIntent[]) => {
      const i = list.findIndex(
        (it) => intentAvailability(it, mode, executionEnabled).kind !== "locked",
      );
      return i < 0 ? 0 : i;
    },
    [mode, executionEnabled],
  );

  const handleInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = e.target.value;
    const cursorPos = e.target.selectionStart;
    setInputValue(value);

    if (typedTrigger(value, cursorPos, "/")) {
      closeMentionMenu();
      setSlashIndex(cursorPos - 1);
      setQuery("");
      setActiveIndex(firstSelectable(matchIntents("")));
      setMenuOpen(true);
      return;
    }
    if (typedTrigger(value, cursorPos, "@")) {
      closeMenu();
      setAtIndex(cursorPos - 1);
      setMentionQuery("");
      setMentionKind(null);
      setMentionOpen(true);
      return;
    }
    if (mentionOpen) {
      const text = value.substring(atIndex + 1, cursorPos);
      if (
        value[atIndex] !== "@" ||
        cursorPos <= atIndex ||
        text.includes("\n") ||
        text.includes("@") ||
        text.length > MAX_MENTION_QUERY ||
        // Nothing matched and they kept typing words — it's a sentence.
        (search.data && !search.loading && rows.length === 0 && /\s$/.test(text))
      ) {
        closeMentionMenu();
        return;
      }
      setMentionQuery(text);
      return;
    }
    if (!menuOpen) return;
    const text = value.substring(slashIndex + 1, cursorPos);
    const matches = matchIntents(text);
    if (
      value[slashIndex] !== "/" ||
      cursorPos <= slashIndex ||
      text.includes("\n") ||
      text.length > MAX_QUERY_CHARS ||
      // "/etc/hosts", "/tmp" — a path, not a menu search.
      text.includes("/") ||
      (matches.length === 0 && text.length >= 3)
    ) {
      closeMenu();
      return;
    }
    setQuery(text);
    setActiveIndex(firstSelectable(matches));
  };

  const selectIntent = (picked: ComposerIntent) => {
    const availability = intentAvailability(picked, mode, executionEnabled);
    if (availability.kind === "locked") return;
    if (availability.kind === "switch") onModeChange?.(availability.mode);

    // Remove the "/query" text the menu was filtering on.
    const el = textareaRef.current;
    const cursorPos = el?.selectionStart ?? slashIndex + 1 + query.length;
    const before = inputValue.substring(0, slashIndex);
    const after = inputValue.substring(cursorPos);
    const next = `${before}${after}`;
    setInputValue(next);
    setIntentId(picked.id);
    closeMenu();
    requestAnimationFrame(() => {
      if (!el) return;
      el.focus();
      el.selectionStart = before.length;
      el.selectionEnd = before.length;
      handleAutoResize();
    });
  };

  // The "/" button: same as typing "/" at the caret, so typing after it
  // still filters the menu. Clicking again while open takes the "/" back out.
  const toggleIntentMenu = () => {
    if (isDisabled) return;
    const el = textareaRef.current;
    if (menuOpen) {
      const cursorPos = el?.selectionStart ?? slashIndex + 1 + query.length;
      const before = inputValue.substring(0, slashIndex);
      const after = inputValue.substring(Math.max(cursorPos, slashIndex + 1));
      setInputValue(`${before}${after}`);
      closeMenu();
      requestAnimationFrame(() => {
        if (!el) return;
        el.focus();
        el.selectionStart = before.length;
        el.selectionEnd = before.length;
        handleAutoResize();
      });
      return;
    }
    closeMentionMenu();
    const pos = el?.selectionStart ?? inputValue.length;
    const before = inputValue.substring(0, pos);
    const after = inputValue.substring(el?.selectionEnd ?? pos);
    // A "/" only opens the menu at the start or after whitespace.
    const lead = before && !/\s$/.test(before) ? " " : "";
    const next = `${before}${lead}/${after}`;
    const at = before.length + lead.length;
    setInputValue(next);
    setSlashIndex(at);
    setQuery("");
    setActiveIndex(firstSelectable(matchIntents("")));
    setMenuOpen(true);
    requestAnimationFrame(() => {
      if (!el) return;
      el.focus();
      el.selectionStart = at + 1;
      el.selectionEnd = at + 1;
      handleAutoResize();
    });
  };

  const selectMention = (row: MentionRow) => {
    if (row.type === "more") {
      setMentionKind(row.kind);
      return;
    }
    if (!isRowSelectable(row, mentions)) return;
    const picked = row.mention;
    // Replace the "@query" text with "@Name ".
    const el = textareaRef.current;
    const cursorPos = el?.selectionStart ?? atIndex + 1 + mentionQuery.length;
    const before = inputValue.substring(0, atIndex);
    const after = inputValue.substring(cursorPos);
    const token = `@${picked.name} `;
    setInputValue(`${before}${token}${after}`);
    setMentions((prev) =>
      prev.some((m) => sameMention(m, picked)) ? prev : [...prev, picked],
    );
    closeMentionMenu();
    const caret = before.length + token.length;
    requestAnimationFrame(() => {
      if (!el) return;
      el.focus();
      el.selectionStart = caret;
      el.selectionEnd = caret;
      handleAutoResize();
    });
  };

  const moveMentionActive = (step: 1 | -1) => {
    if (!rows.length) return;
    let i = mentionActive;
    for (let n = 0; n < rows.length; n += 1) {
      i = (i + step + rows.length) % rows.length;
      if (rowSelectable(i)) {
        setMentionActive(i);
        return;
      }
    }
  };

  const moveActive = (step: 1 | -1) => {
    if (!items.length) return;
    let i = activeIndex;
    for (let n = 0; n < items.length; n += 1) {
      i = (i + step + items.length) % items.length;
      if (selectable(i)) {
        setActiveIndex(i);
        return;
      }
    }
  };

  const submit = (e: React.FormEvent | React.KeyboardEvent) => {
    // Swallow while disabled — never let a parent see a submit for a
    // content state they can't act on. Also skip empties.
    if (isDisabled) return;
    if (!inputValue.trim()) return;
    const sent = mentionsInText(inputValue, mentions);
    handleSubmit(e as React.FormEvent, inputValue, {
      intent: intentId ?? undefined,
      mentions: sent.length ? sent : undefined,
    });
    setInputValue("");
    setIntentId(null);
    setMentions([]);
    closeMenu();
    closeMentionMenu();
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (mentionOpen) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeMentionMenu();
        return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        moveMentionActive(e.key === "ArrowDown" ? 1 : -1);
        return;
      }
      if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
        if (rowSelectable(mentionActive)) {
          e.preventDefault();
          selectMention(rows[mentionActive]);
          return;
        }
        // Nothing to pick — the "@…" is just text; fall through to send.
        closeMentionMenu();
      }
    }

    if (menuOpen) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeMenu();
        return;
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        moveActive(e.key === "ArrowDown" ? 1 : -1);
        return;
      }
      if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
        if (selectable(activeIndex)) {
          e.preventDefault();
          selectIntent(items[activeIndex]);
          return;
        }
        // Nothing to pick — the "/…" is just text; fall through to send.
        closeMenu();
      }
    }

    // Backspace in an empty composer removes the picked intent.
    if (
      e.key === "Backspace" &&
      intentId &&
      !inputValue &&
      textareaRef.current?.selectionStart === 0
    ) {
      setIntentId(null);
      return;
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit(e);
    }
  };

  React.useEffect(() => {
    handleAutoResize();
  }, [handleAutoResize]);

  // A mode switch that can't serve the picked intent drops it (e.g. the
  // user picked "Run workflow", then went back to Research).
  React.useEffect(() => {
    if (intent && !intent.modes.includes(mode)) setIntentId(null);
  }, [intent, mode]);

  // Seed the composer from an external action (history row, "Run it now")
  // without sending — the user reviews and presses send. `nonce` lets the
  // same text be re-applied on repeat clicks.
  React.useEffect(() => {
    if (!seed) return;
    setInputValue(seed.text);
    const el = textareaRef.current;
    if (el) {
      el.focus();
      const len = seed.text.length;
      requestAnimationFrame(() => {
        el.selectionStart = len;
        el.selectionEnd = len;
        handleAutoResize();
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seed?.nonce]);

  React.useEffect(() => {
    if (!menuOpen && !mentionOpen) return;
    const handleClickOutside = (e: MouseEvent) => {
      if (
        textareaRef.current &&
        !textareaRef.current.contains(e.target as Node) &&
        !(e.target as Element).closest(
          "[data-intent-menu],[data-intent-trigger],[data-mention-menu]",
        )
      ) {
        closeMenu();
        closeMentionMenu();
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, [menuOpen, mentionOpen, closeMenu, closeMentionMenu]);

  return (
    <div className={`thin-scrollbar ${id ? "w-full" : "w-full mx-auto"}`}>
      <div className="relative w-[100%] mx-auto">
        {menuOpen && !isDisabled && (
          <IntentMenu
            items={items}
            activeIndex={activeIndex}
            mode={mode}
            executionEnabled={executionEnabled}
            onHover={(i) => selectable(i) && setActiveIndex(i)}
            onSelect={selectIntent}
          />
        )}
        {mentionOpen && !isDisabled && (
          <MentionMenu
            rows={rows}
            activeIndex={mentionActive}
            query={mentionQuery}
            kind={mentionKind}
            loading={search.loading}
            failed={search.failed}
            hasData={!!search.data}
            kindHasMore={!!(mentionKind && search.data?.more[mentionKind])}
            picked={mentions}
            onKind={setMentionKind}
            onHover={(i) => rowSelectable(i) && setMentionActive(i)}
            onSelect={selectMention}
          />
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit(e);
          }}
          className="flex px-2"
        >
          <div className="w-full flex flex-col justify-between bg-ui-panel rounded-2xl border border-ui-line px-2 py-2 shadow-sm transition-colors focus-within:border-ui-line-strong">
            {mentions.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 px-2 pt-1">
                {mentions.map((m) => (
                  <MentionChip
                    key={`${m.kind}-${m.id}`}
                    mention={m}
                    // The "@Name" text stays; it's just no longer a link.
                    onRemove={() =>
                      setMentions((prev) => prev.filter((p) => !sameMention(p, m)))
                    }
                  />
                ))}
              </div>
            )}
            <div className="relative my-auto">
              {/* Backdrop: must match the textarea's font, padding and
                  wrapping exactly, or the caret drifts off the text. Colour
                  only — never weight/size — for the same reason. */}
              <div
                ref={backdropRef}
                aria-hidden
                className={`pointer-events-none absolute inset-0 overflow-hidden whitespace-pre-wrap break-words px-2 py-2 thin-scrollbar text-ui-ink ${
                  isDisabled ? "opacity-60" : ""
                }`}
                style={COMPOSER_TEXT_STYLE}
              >
                {splitMentions(inputValue, mentions).map((part, i) =>
                  typeof part === "string" ? (
                    <React.Fragment key={i}>{part}</React.Fragment>
                  ) : (
                    <span
                      key={i}
                      className="text-sky-600 dark:text-sky-400"
                    >
                      @{part.name}
                    </span>
                  ),
                )}
                {/* A trailing newline needs a character after it to take up
                    a line, as it does in the textarea. */}
                {inputValue.endsWith("\n") ? " " : null}
              </div>
              <Textarea
                placeholder={placeholder ?? MODE_PLACEHOLDERS[mode]}
                className="relative resize-none border-0 focus-visible:ring-0 focus-visible:ring-offset-0 px-2 py-2 bg-transparent shadow-none thin-scrollbar text-transparent caret-ui-ink placeholder:text-ui-ink-3 disabled:opacity-60"
                rows={2}
                ref={textareaRef}
                value={inputValue}
                disabled={isDisabled}
                onInput={handleAutoResize}
                onScroll={syncBackdrop}
                onChange={handleInputChange}
                onKeyDown={handleKeyDown}
                aria-expanded={menuOpen || mentionOpen}
                aria-haspopup="listbox"
                style={{
                  ...COMPOSER_TEXT_STYLE,
                  minHeight: "auto",
                  maxHeight: maxHeightPx,
                  overflowY: "hidden",
                }}
              />
            </div>

            <div className="flex items-center justify-between">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <InputTypeGroup
                  value={mode}
                  onChange={(m) => onModeChange?.(m)}
                  disabled={isDisabled}
                  executionEnabled={executionEnabled}
                />
                {onSummarize && (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        // Keep focus (and the caret) in the textarea.
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={onSummarize}
                        disabled={isDisabled || summarizing}
                        aria-label="Summarize earlier messages"
                        aria-busy={summarizing}
                        className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-ui-line text-ui-ink-2 transition-colors hover:bg-ui-hover hover:text-ui-ink disabled:opacity-40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40"
                      >
                        {summarizing ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <ListCollapse className="h-3.5 w-3.5" />
                        )}
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>
                      <p>{summarizing ? "Summarizing…" : "Summarize earlier messages"}</p>
                    </TooltipContent>
                  </Tooltip>
                )}
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      type="button"
                      data-intent-trigger
                      // Keep focus (and the caret) in the textarea.
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={toggleIntentMenu}
                      disabled={isDisabled}
                      aria-label="Choose an action"
                      aria-pressed={menuOpen}
                      className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-md border font-mono text-sm leading-none transition-colors disabled:opacity-40 ${
                        menuOpen
                          ? "border-ui-accent/50 bg-ui-accent-soft text-ui-accent-ink"
                          : "border-ui-line text-ui-ink-2 hover:bg-ui-hover hover:text-ui-ink"
                      }`}
                    >
                      /
                    </button>
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>Actions</p>
                  </TooltipContent>
                </Tooltip>
                {intent && (
                  <IntentChip intent={intent} onRemove={() => setIntentId(null)} />
                )}
              </div>

              <div className="flex items-center justify-between">
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      onClick={(e) => {
                        e.preventDefault();
                        submit(e);
                      }}
                      type="submit"
                      disabled={isDisabled || !inputValue.trim()}
                      className="h-8 w-8 p-0 rounded-full bg-ui-accent text-ui-on-accent hover:bg-ui-accent/90 disabled:bg-ui-sunken disabled:text-ui-ink-3 disabled:opacity-100 disabled:hover:bg-ui-sunken"
                    >
                      <Send size={18} />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>
                    <p>{isDisabled ? "Waiting for response..." : "Send Message"}</p>
                  </TooltipContent>
                </Tooltip>
              </div>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
};

export default ChatInput;

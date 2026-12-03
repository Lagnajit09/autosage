/**
 * "/" menu above the chat composer: pick what the message is about.
 *
 * Purely presentational — ChatInput owns the open state, the filter text
 * (what's typed after "/") and keyboard navigation, so focus never leaves
 * the textarea.
 */

import { Lock, ArrowRightLeft } from "lucide-react";
import React from "react";

import type { ChatMode } from "./InputTypeGroup";
import {
  MODE_LABELS,
  intentAvailability,
  type ComposerIntent,
} from "./intents";

interface IntentMenuProps {
  items: ComposerIntent[];
  activeIndex: number;
  mode: ChatMode;
  executionEnabled: boolean;
  onHover: (index: number) => void;
  onSelect: (intent: ComposerIntent) => void;
}

const IntentMenu = ({
  items,
  activeIndex,
  mode,
  executionEnabled,
  onHover,
  onSelect,
}: IntentMenuProps) => {
  const activeRef = React.useRef<HTMLButtonElement | null>(null);

  React.useEffect(() => {
    activeRef.current?.scrollIntoView({ block: "nearest" });
  }, [activeIndex]);

  return (
    <div
      data-intent-menu
      role="listbox"
      aria-label="What is this message about?"
      className="absolute bottom-full left-2 right-2 z-50 mb-2 max-h-80 overflow-y-auto thin-scrollbar rounded-xl border border-gray-200 bg-white py-1.5 shadow-lg dark:border-gray-700 dark:bg-[#1f1f1f] sm:right-auto sm:w-80"
    >
      <p className="px-3 pb-1 pt-0.5 text-[11px] font-medium uppercase tracking-wide text-gray-400">
        What's this about?
      </p>
      {items.length === 0 ? (
        <p className="px-3 py-2 text-xs text-gray-500 dark:text-gray-400">
          No match — keep typing to send it as a message.
        </p>
      ) : (
        items.map((intent, i) => {
          const showGroup = i === 0 || items[i - 1].group !== intent.group;
          const availability = intentAvailability(intent, mode, executionEnabled);
          const locked = availability.kind === "locked";
          const active = i === activeIndex;
          const Icon = intent.icon;
          return (
            <React.Fragment key={intent.id}>
              {showGroup && (
                <p className="px-3 pb-0.5 pt-2 text-[11px] font-semibold text-gray-500 dark:text-gray-400">
                  {intent.group}
                </p>
              )}
              <button
                ref={active ? activeRef : undefined}
                type="button"
                role="option"
                aria-selected={active}
                aria-disabled={locked}
                disabled={locked}
                // mousedown, not click: keeps focus in the textarea.
                onMouseDown={(e) => {
                  e.preventDefault();
                  if (!locked) onSelect(intent);
                }}
                onMouseEnter={() => onHover(i)}
                title={locked ? availability.reason : undefined}
                className={`flex w-full items-center gap-2.5 px-3 py-1.5 text-left transition-colors ${
                  active && !locked ? "bg-purple-50 dark:bg-purple-900/30" : ""
                } ${locked ? "cursor-not-allowed opacity-50" : "cursor-pointer"}`}
              >
                <Icon className="h-4 w-4 shrink-0 text-purple-500" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm text-gray-900 dark:text-gray-100">
                    {intent.label}
                  </span>
                  <span className="block truncate text-[11px] text-gray-500 dark:text-gray-400">
                    {availability.kind === "switch"
                      ? `Switches to ${MODE_LABELS[availability.mode]} mode`
                      : locked
                        ? availability.reason
                        : intent.hint}
                  </span>
                </span>
                {availability.kind === "switch" && (
                  <ArrowRightLeft className="h-3.5 w-3.5 shrink-0 text-gray-400" />
                )}
                {locked && <Lock className="h-3.5 w-3.5 shrink-0 text-gray-400" />}
              </button>
            </React.Fragment>
          );
        })
      )}
    </div>
  );
};

export default IntentMenu;

/** A picked intent shown inside the composer (and on sent messages). */
export const IntentChip = ({
  intent,
  onRemove,
}: {
  intent: ComposerIntent;
  onRemove?: () => void;
}) => {
  const Icon = intent.icon;
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded-full bg-purple-200/70 px-2 py-0.5 text-[11px] font-medium text-purple-900 dark:bg-purple-800/50 dark:text-purple-100">
      <Icon className="h-3 w-3 shrink-0" />
      <span className="truncate">{intent.label}</span>
      {onRemove && (
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Remove "${intent.label}"`}
          className="ml-0.5 rounded-full px-1 leading-none hover:bg-purple-300/70 dark:hover:bg-purple-700/60"
        >
          ×
        </button>
      )}
    </span>
  );
};

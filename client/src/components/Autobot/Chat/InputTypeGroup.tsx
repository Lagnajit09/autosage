/**
 * Chat-mode segmented control (Research / Generation / Execution).
 *
 * Modes bias the system prompt:
 *   • Research   — read-only exploration (list_*, read_*).
 *   • Generation — create/modify scripts and workflows.
 *   • Execution  — run workflows/scripts from chat. BYO-only (AD-B3b): users
 *     on shared/admin keys can't execute, so the option locks until a BYO
 *     LLM config is selected (`executionEnabled`).
 */

import { Search, Atom, Cpu, Check, Lock } from "lucide-react";
import React from "react";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { DocsLink } from "@/components/DocsLink";
import type { DocsTopic } from "@/lib/docs";

export type ChatMode = "research" | "generation" | "execution";

interface InputTypeGroupProps {
  value: ChatMode;
  onChange: (mode: ChatMode) => void;
  /** Outer container disables all buttons (e.g. while a stream is in
   * flight — you can't change the mode mid-turn). */
  disabled?: boolean;
  /** Execution is BYO-only (AD-B3b). When false, the option is locked with a
   * "bring your own key" explanation rather than hidden. */
  executionEnabled?: boolean;
}

interface ButtonConfig {
  id: ChatMode;
  label: string;
  icon: typeof Search;
  short: string;
  description: string;
  /** Modes still in development show a Lock icon and refuse selection. */
  comingSoon?: boolean;
  /** Requires a BYO LLM config (gated by `executionEnabled`). */
  requiresByo?: boolean;
}

const BUTTONS: ButtonConfig[] = [
  {
    id: "research",
    label: "Research",
    icon: Search,
    short: "Explore your library and the docs",
    description:
      "Read existing scripts, workflows, and vault entries. Autobot won't create or modify anything in this mode.",
  },
  {
    id: "generation",
    label: "Generation",
    icon: Atom,
    short: "Create scripts and workflows",
    description:
      "Generate new scripts and workflows from a description. Autobot uses your library context and can update existing items too.",
  },
  {
    id: "execution",
    label: "Execution",
    icon: Cpu,
    short: "Run workflows and scripts",
    description:
      "Trigger workflow and script runs and watch them live, then investigate failures. Requires your own API key (BYO).",
    requiresByo: true,
  },
];

const InputTypeGroup: React.FC<InputTypeGroupProps> = ({
  value,
  onChange,
  disabled = false,
  executionEnabled = false,
}) => {
  return (
    <div className="flex items-center rounded-lg border border-ui-line bg-ui-sunken p-0.5 w-fit">
      {BUTTONS.map(
        ({
          id,
          label,
          short,
          description,
          icon: Icon,
          comingSoon,
          requiresByo,
        }) => {
          const active = value === id;
          const byoLocked = !!requiresByo && !executionEnabled;
          const showLock = comingSoon || byoLocked;
          const isLocked = showLock || disabled;
          const status = comingSoon
            ? "Coming Soon"
            : byoLocked
              ? "BYO key required"
              : "Enabled";
          return (
            <Tooltip key={id}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  onClick={() => {
                    if (isLocked) return;
                    onChange(id);
                  }}
                  disabled={isLocked}
                  className={`flex items-center gap-2 px-4 py-2 rounded-lg transition-all
                    ${
                      active
                        ? "bg-ui-panel text-ui-ink shadow-sm"
                        : "text-ui-ink-3 hover:text-ui-ink"
                    }
                    ${
                      showLock
                        ? "opacity-50 cursor-not-allowed hover:text-ui-ink-3"
                        : disabled
                          ? "opacity-60 cursor-not-allowed"
                          : ""
                    }`}
                  aria-pressed={active}
                  aria-label={`${label} mode${showLock ? " (locked)" : ""}`}
                >
                  {showLock ? (
                    <Lock size={16} strokeWidth={2} />
                  ) : (
                    <Icon
                      size={18}
                      strokeWidth={2}
                      className={active ? "text-ui-accent" : ""}
                    />
                  )}
                </button>
              </TooltipTrigger>
              <TooltipContent
                side="bottom"
                className="rounded-xl border border-ui-line bg-ui-raised shadow-lg"
              >
                <TooltipContentBox
                  label={label}
                  short={short}
                  description={description}
                  status={status}
                  statusOk={!showLock}
                  tag="Chat Mode"
                  docs={
                    byoLocked
                      ? { to: "personalModels", label: "Add a personal model" }
                      : id === "execution"
                        ? { to: "executionCopilot", label: "Execution guide" }
                        : { to: "modes", label: "About modes" }
                  }
                />
              </TooltipContent>
            </Tooltip>
          );
        },
      )}
    </div>
  );
};

export default InputTypeGroup;

interface TooltipContentBoxProps {
  label: string;
  short: string;
  description: string;
  status?: string;
  statusOk?: boolean;
  tag?: string;
  /** Docs link at the end of the description (Radix tooltips stay open
   * while hovered, so it's clickable). */
  docs?: { to: DocsTopic; label: string };
}

const TooltipContentBox = ({
  label,
  short,
  description,
  status,
  statusOk = true,
  tag,
  docs,
}: TooltipContentBoxProps) => {
  return (
    <div className="bg-transparent text-ui-ink p-3 rounded-lg w-[220px]">
      <div className="flex items-center justify-between mb-1">
        <span className="text-sm font-medium">{label}</span>
        {status && (
          <div
            className={`flex items-center gap-1 text-xs ${
              statusOk
                ? "text-ui-ok"
                : "text-ui-warn"
            }`}
          >
            {statusOk ? (
              <Check size={14} strokeWidth={2} />
            ) : (
              <Lock size={12} strokeWidth={2} />
            )}{" "}
            {status}
          </div>
        )}
      </div>
      <p className="text-xs text-ui-ink-2 leading-snug">
        {short}
      </p>

      <div className="h-px my-2 bg-ui-line" />

      <p className="text-[11px] text-ui-ink-2">
        {description}
        {docs && (
          <>
            {" "}
            <DocsLink to={docs.to}>{docs.label}</DocsLink>
          </>
        )}
      </p>

      {tag && (
        <div className="mt-2 text-[10px] text-ui-accent-ink uppercase tracking-wide">
          {tag}
        </div>
      )}
    </div>
  );
};

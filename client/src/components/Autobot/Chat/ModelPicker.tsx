/**
 * Slim model picker for the chat input.
 *
 * Existing thread → PATCHes `Thread.llm_config`.
 * Welcome screen → held by parent, passed to `createThread`.
 *
 * "Default" maps to `null` — backend falls through to user settings, then admin.
 */

import { ChevronDown, Sparkles } from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { DocsLink } from "@/components/DocsLink";
import type { LLMConfig } from "@/lib/api/autobot";

interface ModelPickerProps {
  /** Currently-selected config id. `null` means "use default" (no thread
   * override). */
  selectedConfigId: string | null;
  configs: LLMConfig[];
  /** Id of the user's global default, used to annotate which fall-through
   * choice the "Default" option will resolve to. Optional. */
  userDefaultId?: string | null;
  /** True while the parent is loading configs OR persisting a change. */
  disabled?: boolean;
  onChange: (newConfigId: string | null) => void;
}

const PROVIDER_LABELS: Record<string, string> = {
  gemini: "Gemini",
  groq: "Groq",
  openrouter: "OpenRouter",
  anthropic: "Anthropic",
  openai: "OpenAI",
  azure_openai: "Azure OpenAI",
  custom: "Custom",
};

const formatConfigLabel = (config: LLMConfig): string => {
  const provider = PROVIDER_LABELS[config.provider] || config.provider;
  return `${config.name} (${provider})`;
};

export const ModelPicker = ({
  selectedConfigId,
  configs,
  userDefaultId,
  disabled = false,
  onChange,
}: ModelPickerProps) => {
  const selected =
    selectedConfigId != null
      ? configs.find((c) => c.id === selectedConfigId)
      : null;
  const userDefault =
    userDefaultId != null ? configs.find((c) => c.id === userDefaultId) : null;

  const triggerLabel = selected
    ? formatConfigLabel(selected)
    : userDefault
      ? `Default (${formatConfigLabel(userDefault)})`
      : "Default LLM Models";

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild disabled={disabled}>
        <button
          type="button"
          className="inline-flex items-center gap-1.5 rounded-full border border-ui-line bg-ui-panel px-3 py-1 text-xs font-medium text-ui-ink-2 hover:bg-ui-hover hover:text-ui-ink transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40 disabled:opacity-50 disabled:cursor-not-allowed max-w-[260px]"
          title={triggerLabel}
        >
          <Sparkles className="h-3 w-3 shrink-0 text-ui-accent" />
          <span className="truncate">{triggerLabel}</span>
          <ChevronDown className="h-3 w-3 shrink-0 opacity-70" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className="w-[300px] rounded-lg bg-ui-raised border-ui-line text-ui-ink shadow-lg"
      >
        <DropdownMenuLabel className="text-xs font-medium text-ui-ink-3">
          Model for this chat
        </DropdownMenuLabel>
        <div className="px-2 pb-2 text-[10px] leading-snug text-ui-ink-3">
          Per-chat choice. To change your global default, open Customize.{" "}
          <DocsLink to="personalModels">Personal models</DocsLink>
        </div>
        <DropdownMenuItem
          onClick={() => onChange(null)}
          className={`cursor-pointer text-sm ${
            selectedConfigId === null
              ? "bg-ui-accent-soft text-ui-accent-ink focus:bg-ui-accent-soft focus:text-ui-accent-ink"
              : "text-ui-ink-2 focus:bg-ui-hover focus:text-ui-ink"
          }`}
        >
          <div className="flex flex-col">
            <span className="font-medium">Default</span>
            <span className="text-[11px] text-ui-ink-3">
              {userDefault
                ? `Uses ${formatConfigLabel(userDefault)}`
                : "Uses the system's free LLM models"}
            </span>
          </div>
        </DropdownMenuItem>

        {configs.length > 0 && (
          <DropdownMenuSeparator className="bg-ui-line" />
        )}

        {configs.map((config) => (
          <DropdownMenuItem
            key={config.id}
            onClick={() => onChange(config.id)}
            className={`cursor-pointer text-sm ${
              selectedConfigId === config.id
                ? "bg-ui-accent-soft text-ui-accent-ink focus:bg-ui-accent-soft focus:text-ui-accent-ink"
                : "text-ui-ink-2 focus:bg-ui-hover focus:text-ui-ink"
            }`}
          >
            <div className="flex flex-col">
              <span className="font-medium">{config.name}</span>
              <span className="text-[11px] text-ui-ink-3 truncate">
                {PROVIDER_LABELS[config.provider] || config.provider} ·{" "}
                {config.model_name.split("/").pop() || config.model_name}
              </span>
            </div>
          </DropdownMenuItem>
        ))}

        {configs.length === 0 && (
          <div className="px-2 py-2 text-xs text-ui-ink-3">
            No personal keys yet. Add one in Customize → LLM Keys.
          </div>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
};

export default ModelPicker;

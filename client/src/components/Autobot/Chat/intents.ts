/**
 * Composer intents — the "/" menu.
 *
 * An intent tells Autobot what the message is about, so it can send only the
 * instructions that task needs instead of guessing from keywords. It never
 * changes what Autobot is allowed to do — that's still the mode.
 *
 * Mirrors `autobot/llm/context.py::INTENTS` (ids + which modes can use them).
 * The server re-checks everything and ignores an intent the mode can't use.
 */

import {
  FilePlus2,
  FileSearch,
  FileCode2,
  History,
  KeyRound,
  Pencil,
  Play,
  SearchCode,
  Stethoscope,
  Workflow,
  type LucideIcon,
} from "lucide-react";

import type { ChatMode } from "./InputTypeGroup";

export type IntentId =
  | "workflow.create"
  | "workflow.update"
  | "workflow.analyze"
  | "workflow.run"
  | "script.create"
  | "script.update"
  | "script.analyze"
  | "script.run"
  | "run.investigate"
  | "run.history"
  | "vault.find";

export interface ComposerIntent {
  id: IntentId;
  label: string;
  group: "Workflows" | "Scripts" | "Runs" | "Vault";
  hint: string;
  icon: LucideIcon;
  /** Modes whose tools can do this. The first one is where the menu
   * switches to when the current mode can't. */
  modes: ChatMode[];
}

const BUILD: ChatMode[] = ["generation", "execution"];
const READ: ChatMode[] = ["research", "generation", "execution"];
const RUN: ChatMode[] = ["execution"];

export const INTENTS: ComposerIntent[] = [
  { id: "workflow.create", label: "Create workflow", group: "Workflows",
    hint: "Build a new workflow", icon: Workflow, modes: BUILD },
  { id: "workflow.update", label: "Update workflow", group: "Workflows",
    hint: "Change an existing workflow", icon: Pencil, modes: BUILD },
  { id: "workflow.analyze", label: "Explain workflow", group: "Workflows",
    hint: "What a workflow does and how", icon: SearchCode, modes: READ },
  { id: "workflow.run", label: "Run workflow", group: "Workflows",
    hint: "Preview, then run a workflow", icon: Play, modes: RUN },
  { id: "script.create", label: "Create script", group: "Scripts",
    hint: "Write a new script", icon: FilePlus2, modes: BUILD },
  { id: "script.update", label: "Update script", group: "Scripts",
    hint: "Edit an existing script", icon: FileCode2, modes: BUILD },
  { id: "script.analyze", label: "Explain script", group: "Scripts",
    hint: "What a script does", icon: FileSearch, modes: READ },
  { id: "script.run", label: "Run script", group: "Scripts",
    hint: "Run a script on a server", icon: Play, modes: RUN },
  { id: "run.investigate", label: "Investigate a failed run", group: "Runs",
    hint: "Find why a run failed", icon: Stethoscope, modes: READ },
  { id: "run.history", label: "Run history", group: "Runs",
    hint: "Recent workflow and script runs", icon: History, modes: READ },
  { id: "vault.find", label: "Find servers & credentials", group: "Vault",
    hint: "Look up vault ids to bind", icon: KeyRound, modes: READ },
];

export const INTENT_BY_ID: Record<string, ComposerIntent> = Object.fromEntries(
  INTENTS.map((i) => [i.id, i]),
);

export const MODE_LABELS: Record<ChatMode, string> = {
  research: "Research",
  generation: "Generation",
  execution: "Execution",
};

export type IntentAvailability =
  | { kind: "ready" }
  | { kind: "switch"; mode: ChatMode }
  | { kind: "locked"; reason: string };

/** Can `intent` be used now — as is, after a mode switch, or not at all. */
export const intentAvailability = (
  intent: ComposerIntent,
  mode: ChatMode,
  executionEnabled: boolean,
): IntentAvailability => {
  if (intent.modes.includes(mode)) return { kind: "ready" };
  const target = intent.modes.find(
    (m) => m !== "execution" || executionEnabled,
  );
  if (!target) {
    return {
      kind: "locked",
      reason: "Needs Execution mode — select your own model key first",
    };
  }
  return { kind: "switch", mode: target };
};

/** Menu filter: every word typed after "/" must appear in label or group. */
export const matchIntents = (query: string): ComposerIntent[] => {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return INTENTS;
  return INTENTS.filter((i) => {
    const hay = `${i.label} ${i.group} ${i.id}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
};

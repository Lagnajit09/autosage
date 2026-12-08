/**
 * Where each in-app "Learn more" link points in the docs site
 * (autosage-docs, Docusaurus; `DOCS_BASE_URL` per environment).
 *
 * One map so a moved page or renamed heading is fixed in one place. Anchors
 * are Docusaurus heading slugs (or explicit `{#id}`s in the markdown).
 */

import { DOCS_BASE_URL } from "@/lib/api-client";

export const DOCS = {
  autobot: "/docs/autobot-intro",
  chatInterface: "/docs/autobot/chat-interface",
  modes: "/docs/autobot/chat-interface#modes",
  messageBox: "/docs/autobot/chat-interface#the-message-box",
  customizing: "/docs/autobot/customizing",
  customInstructions: "/docs/autobot/customizing#custom-instructions",
  threadOverrides: "/docs/autobot/customizing#per-thread-overrides",
  personalModels: "/docs/autobot/personal-models",
  modelIds: "/docs/autobot/personal-models#providers-and-model-ids",
  modelLimits: "/docs/autobot/personal-models#context-window-and-max-output",
  summarizerModel: "/docs/autobot/personal-models#summarizer-model",
  summaries: "/docs/autobot/long-chats-and-summaries",
  summaryBlock: "/docs/autobot/long-chats-and-summaries#the-summary-block",
  manySteps: "/docs/autobot/long-chats-and-summaries#when-one-message-needs-many-steps",
  tokens: "/docs/autobot/tokens-and-efficiency",
  tokenHabits: "/docs/autobot/tokens-and-efficiency#habits-that-save-tokens-and-get-better-answers",
  dashboard: "/docs/autobot/dashboard",
  dashboardTiles: "/docs/autobot/dashboard#the-five-tiles",
  dashboardMessages: "/docs/autobot/dashboard#todays-messages",
  dashboardTools: "/docs/autobot/dashboard#tools",
  executionCopilot: "/docs/autobot/execution-copilot",
  secureSecret: "/docs/autobot/execution-copilot#secure-password-side-channel",
  limits: "/docs/autobot/limits-and-privacy",
  limitsAndQuotas: "/docs/autobot/limits-and-privacy#limits-and-quotas",
  troubleshooting: "/docs/autobot/limits-and-privacy#troubleshooting",
} as const;

export type DocsTopic = keyof typeof DOCS;

export const docsUrl = (topic: DocsTopic): string =>
  `${DOCS_BASE_URL.replace(/\/$/, "")}${DOCS[topic]}`;

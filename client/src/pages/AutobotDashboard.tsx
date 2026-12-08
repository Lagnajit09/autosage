/**
 * Agent Dashboard — usage for Autobot (web) and Sage (SageCode, terminal).
 *
 * Autobot tab: a time-range picker drives five tiles (messages, tokens,
 * tokens per message, personal vs free, summaries), the tool table and the
 * mode / model breakdowns; "Today" adds one row per message with its time,
 * tokens, tools and mode. Totals come from `/api/ai/dashboard/`; per-message
 * and per-tool detail from Django's `/api/autobot/dashboard/activity/`
 * (an older server without it just hides those cards).
 *
 * Styling uses only the `ui-*` theme tokens, so light and dark share roles.
 */

import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@clerk/clerk-react";
import { toast } from "sonner";
import {
  Archive,
  BarChart3,
  Coins,
  Gauge,
  KeyRound,
  ListCollapse,
  Loader2,
  MessageSquare,
  RefreshCw,
  Terminal,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from "recharts";

import { DashboardSidebar } from "@/components/Dashboard/Sidebar";
import { AutobotDashboardHeader } from "@/components/Autobot/DashboardHeader";
import { SidebarProvider } from "@/components/ui/sidebar";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTheme } from "@/contexts/theme/theme-context";
import { cn } from "@/lib/utils";
import { SAGECODE_URL } from "@/lib/api-client";
import {
  type AutobotDashboardData,
  type DashboardActivity,
  type DashboardBucket,
  type DashboardSpan,
  type SageUsageData,
  getDashboard,
  getDashboardActivity,
  getSageUsage,
} from "@/lib/api/autobot";
import {
  BarList,
  Panel,
  QuotaMeter,
  SpanPicker,
  StatTile,
  type SpanOption,
} from "@/components/AgentDashboard/parts";
import { RequestsTable } from "@/components/AgentDashboard/RequestsTable";
import { DocsLink } from "@/components/DocsLink";
import { ToolsTable } from "@/components/AgentDashboard/ToolsTable";
import {
  compactNumber,
  formatNumber,
  percent,
} from "@/components/AgentDashboard/format";

const WEB_SPANS: SpanOption<DashboardSpan>[] = [
  { value: "today", label: "Today" },
  { value: "last_7d", label: "7 days" },
  { value: "last_30d", label: "30 days" },
  { value: "all_time", label: "All time" },
];

const SPAN_NOTE: Record<DashboardSpan, string> = {
  today: "Since 00:00 UTC",
  last_7d: "Rolling 7 days",
  last_30d: "Rolling 30 days",
  all_time: "Everything on record",
};

const MODE_ROWS = [
  { key: "research", label: "Research" },
  { key: "generation", label: "Generation" },
  { key: "execution", label: "Execution" },
  { key: "unknown", label: "Not recorded (older messages)" },
] as const;

const ButtonQuiet = ({
  onClick,
  disabled,
  children,
}: {
  onClick: () => void;
  disabled?: boolean;
  children: React.ReactNode;
}) => (
  <button
    type="button"
    onClick={onClick}
    disabled={disabled}
    className="inline-flex items-center gap-2 rounded-lg border border-ui-line bg-ui-panel px-3 py-1.5 text-xs font-medium text-ui-ink-2 transition-colors hover:bg-ui-hover hover:text-ui-ink disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ui-accent/40"
  >
    {children}
  </button>
);

// ── Tiles ──────────────────────────────────────────────────────────────

const UsageTiles = ({
  bucket,
  messagesLabel = "Messages",
}: {
  bucket: DashboardBucket;
  messagesLabel?: string;
}) => {
  // `messages` exists on newer servers; older ones only count model calls.
  const messages = bucket.messages;
  const summaryTokens = bucket.summary_tokens ?? 0;
  const summaries = bucket.summaries ?? 0;
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
      <StatTile
        icon={<MessageSquare className="h-3.5 w-3.5" />}
        label={messages != null ? messagesLabel : "Model calls"}
        value={formatNumber(messages ?? bucket.requests)}
        hint={
          messages != null
            ? `${formatNumber(bucket.requests)} model call${bucket.requests === 1 ? "" : "s"}`
            : "One per tool round"
        }
      />
      <StatTile
        icon={<Coins className="h-3.5 w-3.5" />}
        label="Tokens"
        value={compactNumber(bucket.total_tokens)}
        exact={`${formatNumber(bucket.total_tokens)} tokens`}
        hint={`${compactNumber(bucket.prompt_tokens)} prompt · ${compactNumber(bucket.completion_tokens)} completion`}
      />
      <StatTile
        icon={<Gauge className="h-3.5 w-3.5" />}
        label={messages != null ? "Per message" : "Per call"}
        value={compactNumber(
          messages != null
            ? (bucket.avg_tokens_per_message ?? 0)
            : bucket.avg_tokens_per_request,
        )}
        hint={`${compactNumber(bucket.avg_tokens_per_request)} per model call`}
      />
      <StatTile
        icon={<KeyRound className="h-3.5 w-3.5" />}
        label="Personal · free"
        value={`${compactNumber(bucket.byo_tokens)} · ${compactNumber(bucket.admin_tokens)}`}
        exact={`Personal models ${formatNumber(bucket.byo_tokens)} · free models ${formatNumber(bucket.admin_tokens)}`}
        hint="Tokens on your models · on free models"
      />
      <StatTile
        icon={<ListCollapse className="h-3.5 w-3.5" />}
        label="Summaries"
        value={compactNumber(summaryTokens)}
        exact={`${formatNumber(summaryTokens)} tokens`}
        hint={
          summaries > 0
            ? `${formatNumber(summaries)} summar${summaries === 1 ? "y" : "ies"} · ${percent(summaryTokens, bucket.total_tokens)} of tokens`
            : "No chat summaries in this period"
        }
      />
    </div>
  );
};

// ── Autobot tab ────────────────────────────────────────────────────────

const WebUsage = ({
  data,
  activity,
  activityFailed,
}: {
  data: AutobotDashboardData;
  activity: DashboardActivity | null;
  activityFailed: boolean;
}) => {
  const spans = WEB_SPANS.filter((s) => s.value !== "last_30d" || data.last_30d);
  const [span, setSpan] = useState<DashboardSpan>("today");
  const bucket = data[span] ?? data.today;
  const tools = activity?.tools[span] ?? [];
  const modes = activity?.modes[span];

  const modeRows = useMemo(
    () =>
      MODE_ROWS.map((m) => ({
        key: m.key,
        label: m.label,
        value: modes?.[m.key] ?? 0,
      })).filter((r) => r.value > 0 || r.key !== "unknown"),
    [modes],
  );
  const modeTotal = modeRows.reduce((s, r) => s + r.value, 0);

  const modelRows = bucket.model_usage.slice(0, 8).map((u) => ({
    key: `${u.provider}/${u.model}`,
    label: (
      <span>
        <span className="text-ui-ink">{u.model}</span>
        <span className="ml-1.5 text-ui-ink-3">{u.provider}</span>
      </span>
    ),
    value: u.count,
    detail: `${formatNumber(u.count)} call${u.count === 1 ? "" : "s"}`,
  }));

  const unavailable = (
    <p className="py-6 text-center text-sm text-ui-ink-3">
      {activityFailed ? "Activity details aren't available right now." : "Loading…"}
    </p>
  );

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <SpanPicker value={span} options={spans} onChange={(v) => setSpan(v)} />
          <span className="text-xs text-ui-ink-3">{SPAN_NOTE[span]}</span>
          <span className="text-xs">
            <DocsLink to="dashboardTiles">What these numbers mean</DocsLink>
          </span>
        </div>
        <QuotaMeter used={data.admin_quota.used} limit={data.admin_quota.limit} />
      </div>

      <UsageTiles bucket={bucket} />

      {span === "today" && (
        <Panel
          title="Today's messages"
          subtitle={
            <>
              Each message you sent today: how long Autobot took, what it
              cost, and which tools it used. Click a row to open the chat.{" "}
              <DocsLink to="tokenHabits">Ways to spend fewer tokens</DocsLink>
            </>
          }
        >
          {activity ? (
            <RequestsTable
              rows={activity.requests_today}
              total={activity.requests_today_total}
            />
          ) : (
            unavailable
          )}
        </Panel>
      )}

      <Panel
        title="Tools"
        subtitle={
          <>
            How often each tool ran, how often it failed, and the tokens it
            accounts for. <DocsLink to="dashboardTools">About these columns</DocsLink>
          </>
        }
      >
        {activity ? <ToolsTable rows={tools} /> : unavailable}
      </Panel>

      <div className="grid gap-5 lg:grid-cols-2">
        <Panel title="Modes" subtitle="Which mode your messages were sent in.">
          {activity ? (
            <BarList
              empty="No messages in this period."
              rows={modeTotal === 0 ? [] : modeRows.map((r) => ({
                ...r,
                detail: `${formatNumber(r.value)} · ${percent(r.value, modeTotal)}`,
              }))}
            />
          ) : (
            unavailable
          )}
        </Panel>
        <Panel title="Models" subtitle="Model calls per model.">
          <BarList rows={modelRows} empty="No model calls in this period." />
        </Panel>
      </div>
    </div>
  );
};

// ── SageCode tab ───────────────────────────────────────────────────────

// Recharts draws SVG attributes, which can't read CSS variables — resolve
// the token to a colour string for the current theme.
const useTokenColor = (name: string): string => {
  const { isDark } = useTheme();
  return useMemo(() => {
    void isDark; // re-read when the theme flips
    const raw = getComputedStyle(document.documentElement)
      .getPropertyValue(name)
      .trim();
    return raw ? `rgb(${raw.split(/\s+/).join(", ")})` : "currentColor";
  }, [name, isDark]);
};

const DailyChart = ({ data }: { data: SageUsageData["daily"] }) => {
  const accent = useTokenColor("--ui-accent");
  const ink3 = useTokenColor("--ui-ink-3");
  const line = useTokenColor("--ui-line");
  const raised = useTokenColor("--ui-raised");
  const ink = useTokenColor("--ui-ink");
  const rows = useMemo(
    () =>
      data.map((d) => ({
        // Parsed as UTC so the label matches the UTC bucket.
        day: new Date(`${d.date}T00:00:00Z`).toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
          timeZone: "UTC",
        }),
        requests: d.requests,
      })),
    [data],
  );
  return (
    <div className="h-48 w-full sm:h-56">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={rows} margin={{ left: -16, right: 8 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={line} vertical={false} />
          <XAxis dataKey="day" stroke={line} tick={{ fill: ink3, fontSize: 11 }} />
          <YAxis allowDecimals={false} stroke={line} tick={{ fill: ink3, fontSize: 11 }} />
          <RechartsTooltip
            contentStyle={{
              backgroundColor: raised,
              border: `1px solid ${line}`,
              borderRadius: 8,
              color: ink,
              fontSize: 12,
            }}
            formatter={(value: number) => [formatNumber(value), "Requests"]}
            cursor={{ fill: line, opacity: 0.4 }}
          />
          <Bar dataKey="requests" fill={accent} radius={[4, 4, 0, 0]} maxBarSize={36} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
};

type SageSpan = "today" | "last_7d" | "all_time";
const SAGE_SPANS: SpanOption<SageSpan>[] = [
  { value: "today", label: "Today" },
  { value: "last_7d", label: "7 days" },
  { value: "all_time", label: "All time" },
];

const SageCodeUsage = ({
  usage,
  quota,
}: {
  usage: SageUsageData | null;
  quota: AutobotDashboardData["admin_quota"] | null;
}) => {
  const [span, setSpan] = useState<SageSpan>("today");
  if (!usage) {
    return (
      <div className="rounded-xl border border-ui-line bg-ui-panel px-6 py-10 text-center">
        <p className="text-sm text-ui-ink">SageCode usage isn't available right now.</p>
        <p className="mt-1 text-xs text-ui-ink-3">
          SageCode is Autosage in your terminal, with Sage as its assistant.{" "}
          <a
            href={SAGECODE_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="text-ui-accent underline underline-offset-2"
          >
            Learn more
          </a>
        </p>
      </div>
    );
  }
  const bucket = usage[span];
  const modelRows = bucket.model_usage.slice(0, 8).map((u) => ({
    key: `${u.provider}/${u.model}`,
    label: (
      <span>
        <span className="text-ui-ink">{u.model}</span>
        <span className="ml-1.5 text-ui-ink-3">{u.provider}</span>
      </span>
    ),
    value: u.count,
  }));
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SpanPicker value={span} options={SAGE_SPANS} onChange={(v) => setSpan(v)} />
        {quota && <QuotaMeter used={quota.used} limit={quota.limit} />}
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile
          icon={<Terminal className="h-3.5 w-3.5" />}
          label="Requests"
          value={formatNumber(bucket.requests)}
          hint={`${formatNumber(bucket.conversations)} conversation${bucket.conversations === 1 ? "" : "s"} · ${formatNumber(bucket.tool_calls)} tool calls`}
        />
        <StatTile
          icon={<Coins className="h-3.5 w-3.5" />}
          label="Tokens"
          value={compactNumber(bucket.total_tokens)}
          exact={`${formatNumber(bucket.total_tokens)} tokens`}
          hint={`${compactNumber(bucket.prompt_tokens)} prompt · ${compactNumber(bucket.completion_tokens)} completion`}
        />
        <StatTile
          icon={<Gauge className="h-3.5 w-3.5" />}
          label="Per request"
          value={compactNumber(bucket.avg_tokens_per_request)}
        />
        <StatTile
          icon={<KeyRound className="h-3.5 w-3.5" />}
          label="Personal · free"
          value={`${compactNumber(bucket.byo_tokens)} · ${compactNumber(bucket.admin_tokens)}`}
          hint="Tokens on your models · on free models"
        />
      </div>
      <div className="grid gap-5 lg:grid-cols-3">
        <Panel title="Requests per day" subtitle="Last 7 days (UTC)." className="lg:col-span-2">
          <DailyChart data={usage.daily} />
        </Panel>
        <Panel title="Devices" subtitle="Where you talked to Sage. Manage sessions on your Profile.">
          <BarList
            empty="No requests yet."
            rows={usage.devices.map((d) => ({
              key: d.device,
              label: d.device,
              value: d.requests,
              detail: `${formatNumber(d.requests)} · ${compactNumber(d.total_tokens)} tokens`,
            }))}
          />
        </Panel>
      </div>
      <Panel title="Models" subtitle="Requests per model.">
        <BarList rows={modelRows} empty="No requests in this period." />
      </Panel>
      {span === "all_time" && (
        <p className="text-xs text-ui-ink-3">
          Sage keeps your latest 100 conversations; deleting one removes its usage too.
        </p>
      )}
    </div>
  );
};

// ── Page ───────────────────────────────────────────────────────────────

const AutobotDashboard = () => {
  const navigate = useNavigate();
  const { getToken } = useAuth();
  const [data, setData] = useState<AutobotDashboardData | null>(null);
  const [activity, setActivity] = useState<DashboardActivity | null>(null);
  const [activityFailed, setActivityFailed] = useState(false);
  const [sage, setSage] = useState<SageUsageData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  // The tab lives in the URL so links (e.g. from `sagex /usage`) can open
  // the SageCode tab directly.
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get("tab") === "sagecode" ? "sagecode" : "web";
  const selectTab = (value: string) =>
    setSearchParams(value === "sagecode" ? { tab: "sagecode" } : {}, {
      replace: true,
    });

  const load = async (signalRefresh = false) => {
    if (signalRefresh) setRefreshing(true);
    else setLoading(true);
    try {
      const token = await getToken();
      if (!token) throw new Error("Not signed in.");
      // Independent: an older server without activity or SageCode usage
      // still shows the totals.
      const [web, detail, terminal] = await Promise.allSettled([
        getDashboard(token),
        getDashboardActivity(token),
        getSageUsage(token),
      ]);
      if (web.status === "fulfilled") setData(web.value);
      else throw web.reason;
      setActivity(detail.status === "fulfilled" ? detail.value : null);
      setActivityFailed(detail.status === "rejected");
      setSage(terminal.status === "fulfilled" ? terminal.value : null);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to load dashboard.";
      toast.error(msg);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <SidebarProvider>
      <div className="flex h-screen w-full overflow-hidden bg-ui-canvas">
        <DashboardSidebar />
        <div className="flex h-full flex-1 flex-col overflow-hidden">
          <AutobotDashboardHeader onConfigsChanged={() => void load(true)} />
          <main className="flex-1 overflow-y-auto px-4 py-5 sm:px-6 sm:py-6">
            <div className="mx-auto max-w-6xl space-y-6">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-ui-accent">
                    <BarChart3 className="h-4 w-4" />
                    <span className="text-xs font-semibold uppercase tracking-wider">
                      Usage analytics
                    </span>
                  </div>
                  <h1 className="mt-1 text-xl font-semibold tracking-tight text-ui-ink">
                    Agent Dashboard
                  </h1>
                  <p className="mt-0.5 text-sm text-ui-ink-3">
                    What Autobot on the web and Sage in your terminal did, and
                    what it cost.{" "}
                    <DocsLink to="dashboard">Dashboard guide</DocsLink>
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <ButtonQuiet onClick={() => navigate("/agent/autobot/archived")}>
                    <Archive className="h-3.5 w-3.5" />
                    <span className="hidden sm:inline">Archived chats</span>
                  </ButtonQuiet>
                  <ButtonQuiet onClick={() => void load(true)} disabled={refreshing || loading}>
                    <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
                    Refresh
                  </ButtonQuiet>
                </div>
              </div>

              {loading ? (
                <div className="flex h-64 items-center justify-center">
                  <div className="flex flex-col items-center gap-3">
                    <Loader2 className="h-7 w-7 animate-spin text-ui-accent" />
                    <span className="text-sm text-ui-ink-3">Loading dashboard…</span>
                  </div>
                </div>
              ) : !data ? (
                <div className="rounded-xl border border-ui-line bg-ui-panel py-10 text-center">
                  <p className="text-sm text-ui-ink-3">Dashboard data unavailable.</p>
                  <div className="mt-4">
                    <ButtonQuiet onClick={() => void load()}>Retry</ButtonQuiet>
                  </div>
                </div>
              ) : (
                <Tabs value={tab} onValueChange={selectTab} className="space-y-5">
                  <TabsList className="h-auto gap-1 rounded-lg border border-ui-line bg-ui-sunken p-0.5">
                    <TabsTrigger
                      value="web"
                      className="gap-2 rounded-md px-3 py-1.5 text-xs text-ui-ink-3 data-[state=active]:bg-ui-panel data-[state=active]:text-ui-ink data-[state=active]:shadow-sm"
                    >
                      <MessageSquare className="h-3.5 w-3.5" />
                      Autobot (web)
                    </TabsTrigger>
                    <TabsTrigger
                      value="sagecode"
                      className="gap-2 rounded-md px-3 py-1.5 text-xs text-ui-ink-3 data-[state=active]:bg-ui-panel data-[state=active]:text-ui-ink data-[state=active]:shadow-sm"
                    >
                      <Terminal className="h-3.5 w-3.5" />
                      SageCode (terminal)
                    </TabsTrigger>
                  </TabsList>
                  <TabsContent value="web" className="mt-0">
                    <WebUsage
                      data={data}
                      activity={activity}
                      activityFailed={activityFailed}
                    />
                  </TabsContent>
                  <TabsContent value="sagecode" className="mt-0">
                    <SageCodeUsage usage={sage} quota={data.admin_quota} />
                  </TabsContent>
                </Tabs>
              )}
            </div>
          </main>
        </div>
      </div>
    </SidebarProvider>
  );
};

export default AutobotDashboard;

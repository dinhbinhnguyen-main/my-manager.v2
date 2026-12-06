import { useEffect, useState } from "react";
import { Play, MonitorPlay, Sparkles, RefreshCw } from "lucide-react";
import { apiFetch, type DashboardSummary, type HealthResponse } from "../lib/api";

interface AccountItem {
  uid: string;
  username: string | null;
  status: string;
  transaction_type: string;
  note: string | null;
}

interface RotationPlan {
  target_weekday: number;
  weekday_label: string;
  total_accounts: number;
  listing_accounts: AccountItem[];
  warmup_accounts: AccountItem[];
  buckets: Record<string, AccountItem[]>;
}

interface PostHistorySummary {
  posts_today: number;
  posts_7d: number;
  unique_properties_7d: number;
  top_properties: {
    property_id: string;
    product_code: string;
    count: number;
    last_posted_at: string;
  }[];
  recent_posts: {
    id: number;
    account_uid: string;
    property_id: string;
    product_code: string | null;
    action_name: string;
    target_group: string | null;
    title: string | null;
    created_at: string;
  }[];
}

interface OverviewPageProps {
  baseUrl: string | null;
  sidecarOnline: boolean;
  summary: (DashboardSummary & { post_history?: PostHistorySummary }) | null;
  health: HealthResponse | null;
  activeRunsCount: number;
  sseConnected: boolean;
  onRunStarted: () => void;
}

const WEEKDAYS = [
  { idx: 0, label: "Monday" },
  { idx: 1, label: "Tuesday" },
  { idx: 2, label: "Wednesday" },
  { idx: 3, label: "Thursday" },
  { idx: 4, label: "Friday" },
  { idx: 5, label: "Saturday" },
  { idx: 6, label: "Sunday" },
];

export function OverviewPage({
  baseUrl,
  sidecarOnline,
  summary,
  health,
  activeRunsCount,
  sseConnected,
  onRunStarted,
}: OverviewPageProps) {
  const [groupId, setGroupId] = useState(0);
  const [statusFilter, setStatusFilter] = useState("live");
  const [selectedDay, setSelectedDay] = useState<string>("");
  const [plan, setPlan] = useState<RotationPlan | null>(null);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const loadPlan = async () => {
    if (!baseUrl || !sidecarOnline) return;
    setLoading(true);
    try {
      const qs = new URLSearchParams({
        group_id: String(groupId),
        status: statusFilter,
      });
      if (selectedDay) qs.set("day", selectedDay);
      const data = await apiFetch<RotationPlan>(
        baseUrl,
        `/api/rotation/plan?${qs.toString()}`
      );
      setPlan(data);
    } catch (e) {
      setMsg(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadPlan();
  }, [baseUrl, sidecarOnline, groupId, statusFilter, selectedDay]);

  const triggerRotation = async (endpoint: string, label: string) => {
    if (!baseUrl) return;
    setMsg(null);
    try {
      await apiFetch(baseUrl, endpoint, {
        method: "POST",
        body: JSON.stringify({
          group_id: groupId,
          day: selectedDay || null,
          status: statusFilter,
          threads: 2,
          use_ai: true,
        }),
      });
      setMsg(`Triggered: ${label}`);
      onRunStarted();
    } catch (e) {
      setMsg(`Error: ${String(e)}`);
    }
  };

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs text-slate-400">Total Accounts</div>
          <div className="mt-1 text-2xl font-bold text-white">
            {summary?.accounts.total ?? 0}
          </div>
          <div className="mt-1 text-xs text-emerald-400">
            Live: {summary?.accounts.live ?? 0} · Checkpoint:{" "}
            {summary?.accounts.checkpoint ?? 0}
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs text-slate-400">Running Containers</div>
          <div className="mt-1 text-2xl font-bold text-white">
            {summary?.containers.running ?? 0} / {summary?.containers.max ?? 0}
          </div>
          <div className="mt-1 text-xs text-slate-400">
            Docker: {health?.docker ? "Ready" : "Unavailable"}
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs text-slate-400">Available Proxies</div>
          <div className="mt-1 text-2xl font-bold text-white">
            {summary?.proxies.available ?? 0} / {summary?.proxies.total ?? 0}
          </div>
          <div className="mt-1 text-xs text-amber-400">
            Working: {summary?.proxies.working ?? 0}
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="text-xs text-slate-400">Background Tasks</div>
          <div className="mt-1 text-2xl font-bold text-white">{activeRunsCount}</div>
          <div className="mt-1 text-xs text-slate-400">
            SSE: {sseConnected ? "Connected" : "Disconnected"}
          </div>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-white">
              7-Day Rotation Schedule {plan ? `— ${plan.weekday_label}` : ""}
            </h2>
            <p className="text-xs text-slate-400">
              Total {plan?.total_accounts ?? 0} accounts · Listing group:{" "}
              <strong className="text-blue-400">
                {plan?.listing_accounts.length ?? 0}
              </strong>{" "}
              · Warmup feed:{" "}
              <strong className="text-emerald-400">
                {plan?.warmup_accounts.length ?? 0}
              </strong>
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="text-xs text-slate-400">
              Group:
              <input
                type="number"
                value={groupId}
                onChange={(e) => setGroupId(Number(e.target.value))}
                className="ml-1.5 w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100"
              />
            </label>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100"
            >
              <option value="live">Status: live</option>
              <option value="all">Status: all</option>
              <option value="idle">Status: idle</option>
            </select>
            <select
              value={selectedDay}
              onChange={(e) => setSelectedDay(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100"
            >
              <option value="">Today (auto)</option>
              {WEEKDAYS.map((d) => (
                <option key={d.idx} value={String(d.idx)}>
                  {d.label}
                </option>
              ))}
            </select>
            <button
              onClick={loadPlan}
              className="rounded border border-slate-700 bg-slate-800 p-1.5 text-slate-300 hover:bg-slate-700"
              title="Refresh"
            >
              <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
            </button>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          <button
            disabled={!sidecarOnline}
            onClick={() =>
              triggerRotation("/api/rotation/start-scrcpy", "Start Rolling Scrcpy")
            }
            className="flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-2 text-xs font-medium text-slate-100 hover:bg-slate-700 disabled:opacity-50"
          >
            <MonitorPlay size={14} className="text-sky-400" />
            Start Rolling Scrcpy
          </button>
          <button
            disabled={!sidecarOnline}
            onClick={() =>
              triggerRotation("/api/rotation/start-listing", "Post Today's Group Listings")
            }
            className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-2 text-xs font-medium text-white hover:bg-blue-500 disabled:opacity-50"
          >
            <Sparkles size={14} />
            Post Today's Group Listings
          </button>
          <button
            disabled={!sidecarOnline}
            onClick={() =>
              triggerRotation("/api/rotation/start-full", "Run Full Rotation")
            }
            className="flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
          >
            <Play size={14} />
            Run Full Rotation
          </button>
        </div>

        {msg && (
          <div className="mt-3 rounded-lg border border-blue-500/30 bg-blue-950/30 px-3 py-2 text-xs text-blue-300">
            {msg}
          </div>
        )}

        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
          {WEEKDAYS.map((d) => {
            const list = plan?.buckets?.[String(d.idx)] || [];
            const isTarget = plan?.target_weekday === d.idx;
            return (
              <div
                key={d.idx}
                className={`rounded-lg border p-3 ${
                  isTarget
                    ? "border-blue-500/60 bg-blue-950/30"
                    : "border-slate-800 bg-slate-950/60"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-100">
                    {d.label}
                  </span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      isTarget
                        ? "bg-blue-600 text-white"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {list.length}
                  </span>
                </div>
                <div className="mt-1 text-[10px] text-slate-400">
                  {isTarget ? "Single Listing" : "Scroll Feed"}
                </div>
                <div className="mt-2 space-y-1 max-h-32 overflow-y-auto">
                  {list.slice(0, 8).map((acc) => (
                    <div
                      key={acc.uid}
                      className="truncate font-mono text-[10px] text-slate-300"
                      title={acc.note || acc.uid}
                    >
                      {acc.uid}
                    </div>
                  ))}
                  {list.length > 8 && (
                    <div className="text-[10px] text-slate-500">
                      +{list.length - 8} more accounts
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {summary?.post_history && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-white">
                CRM Inventory Coverage (7 Days)
              </h2>
              <p className="text-xs text-slate-400">
                Posts today:{" "}
                <strong className="text-emerald-400">
                  {summary.post_history.posts_today}
                </strong>{" "}
                · Posts (7d):{" "}
                <strong className="text-blue-400">
                  {summary.post_history.posts_7d}
                </strong>{" "}
                · Unique properties covered:{" "}
                <strong className="text-amber-400">
                  {summary.post_history.unique_properties_7d}
                </strong>
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="mb-2 text-xs font-medium text-slate-300">
                Top Posted Properties (7d)
              </div>
              {summary.post_history.top_properties.length === 0 ? (
                <div className="text-xs text-slate-500">No posts recorded yet.</div>
              ) : (
                <div className="space-y-1.5 text-xs">
                  {summary.post_history.top_properties.map((tp) => (
                    <div
                      key={tp.property_id}
                      className="flex items-center justify-between rounded border border-slate-800/80 px-2.5 py-1.5"
                    >
                      <span className="font-mono text-slate-200">
                        {tp.product_code || tp.property_id}
                      </span>
                      <span className="rounded bg-blue-500/20 px-1.5 py-0.5 text-[10px] font-medium text-blue-300">
                        {tp.count} posts
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="mb-2 text-xs font-medium text-slate-300">
                Recent Published Posts
              </div>
              {summary.post_history.recent_posts.length === 0 ? (
                <div className="text-xs text-slate-500">No recent posts.</div>
              ) : (
                <div className="space-y-1.5 text-xs">
                  {summary.post_history.recent_posts.slice(0, 5).map((rp) => (
                    <div
                      key={rp.id}
                      className="flex items-center justify-between gap-2 rounded border border-slate-800/80 px-2.5 py-1.5"
                    >
                      <div className="min-w-0">
                        <div className="truncate text-slate-200">
                          {rp.title || rp.product_code || rp.property_id}
                        </div>
                        <div className="truncate font-mono text-[10px] text-slate-400">
                          {rp.account_uid} · {rp.target_group || rp.action_name}
                        </div>
                      </div>
                      <span className="shrink-0 font-mono text-[10px] text-emerald-400">
                        {rp.product_code || rp.property_id}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

import { useEffect, useState } from "react";
import { Play, Plus, Trash2, Ban, RotateCcw, RefreshCw } from "lucide-react";
import { apiFetch } from "../lib/api";
import type { LogLineEvent, ManagedRun } from "../lib/sse";

interface JobRow {
  id: number;
  group_tag: string;
  account_uid: string;
  status: string;
  result_message: string | null;
}

interface BatchStep {
  action: string;
  params: Record<string, unknown>;
}

interface AutomationPageProps {
  baseUrl: string | null;
  sidecarOnline: boolean;
  runs: ManagedRun[];
  logs: LogLineEvent[];
  prefillPropertyId?: string | null;
  onRunStarted: () => void;
}

const ACTION_OPTIONS = [
  { value: "login", label: "Login (Password + 2FA)" },
  { value: "check_login", label: "Check Login" },
  { value: "check_group_limit", label: "Check Group Limit" },
  { value: "single_listing", label: "Single Listing (N groups)" },
  { value: "list_marketplace_share", label: "Marketplace + Share N groups" },
  { value: "list_group_share", label: "Group Listing + Share" },
  { value: "discussion_group", label: "Discussion Group" },
  { value: "scroll_feed", label: "Scroll Feed (Warmup)" },
  { value: "join_group", label: "Join Group" },
  { value: "reel_interactions", label: "Reel Interactions" },
  { value: "open_facebook_scrcpy", label: "Open Facebook + Scrcpy" },
];

export function AutomationPage({
  baseUrl,
  sidecarOnline,
  runs,
  logs,
  prefillPropertyId,
  onRunStarted,
}: AutomationPageProps) {
  const [subTab, setSubTab] = useState<"quick" | "batch" | "jobs">("quick");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [action, setAction] = useState("single_listing");
  const [uidsText, setUidsText] = useState("");
  const [concurrency, setConcurrency] = useState(2);
  const [autoStop, setAutoStop] = useState(true);

  // Dynamic action params
  const [propertyId, setPropertyId] = useState(prefillPropertyId || "");
  const [transactionType, setTransactionType] = useState("rental");
  const [targetCount, setTargetCount] = useState(5);
  const [useAi, setUseAi] = useState(true);
  const [location, setLocation] = useState("Đà Lạt");
  const [durationSec, setDurationSec] = useState(120);
  const [keyword, setKeyword] = useState("Bất động sản Đà Lạt");

  // Batch builder
  const [batchTag, setBatchTag] = useState("batch_01");
  const [batchUidsText, setBatchUidsText] = useState("");
  const [batchSteps, setBatchSteps] = useState<BatchStep[]>([
    { action: "scroll_feed", params: { duration: 60 } },
  ]);

  // Jobs
  const [jobs, setJobs] = useState<JobRow[]>([]);
  const [filterTag, setFilterTag] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (prefillPropertyId) {
      setAction("single_listing");
      setPropertyId(prefillPropertyId);
      setSubTab("quick");
    }
  }, [prefillPropertyId]);

  const loadJobs = async () => {
    if (!baseUrl || !sidecarOnline) return;
    const qs = filterTag ? `?tag=${encodeURIComponent(filterTag)}` : "";
    const data = await apiFetch<{ items: JobRow[] }>(
      baseUrl,
      `/api/automation/jobs${qs}`
    );
    setJobs(data.items);
  };

  useEffect(() => {
    if (subTab === "jobs") loadJobs();
  }, [subTab, baseUrl, sidecarOnline]);

  const buildParams = (act: string): Record<string, unknown> => {
    if (
      ["single_listing", "list_marketplace_share", "list_group_share", "discussion_group"].includes(act)
    ) {
      return {
        property_id: propertyId.trim() || undefined,
        transaction_type: transactionType,
        count: targetCount,
        share_count: targetCount,
        use_ai: useAi,
        location,
      };
    }
    if (act === "scroll_feed" || act === "reel_interactions") {
      return { duration: durationSec };
    }
    if (act === "join_group") {
      return { keyword, count: targetCount };
    }
    return {};
  };

  const handleQuickRun = async () => {
    if (!baseUrl) return;
    const uids = uidsText
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (uids.length === 0) {
      setNotice("Please enter at least 1 UID.");
      return;
    }
    try {
      await apiFetch(baseUrl, "/api/automation/quick-run", {
        method: "POST",
        body: JSON.stringify({
          action,
          uids,
          params: buildParams(action),
          concurrency,
          auto_stop: autoStop,
        }),
      });
      setNotice(`Started background '${action}' for ${uids.length} UID(s).`);
      onRunStarted();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleCreateAndRunBatch = async (runNow: boolean) => {
    if (!baseUrl) return;
    const uids = batchUidsText
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!batchTag.trim() || uids.length === 0 || batchSteps.length === 0) {
      setNotice("Enter Tag, UIDs, and at least 1 step.");
      return;
    }
    try {
      const res = await apiFetch<{ created: number }>(
        baseUrl,
        "/api/automation/batches",
        {
          method: "POST",
          body: JSON.stringify({
            tag: batchTag.trim(),
            uids,
            steps: batchSteps,
            auto_stop: true,
          }),
        }
      );
      if (runNow) {
        await apiFetch(baseUrl, "/api/automation/batches/run", {
          method: "POST",
          body: JSON.stringify({ tag: batchTag.trim(), threads: concurrency }),
        });
        onRunStarted();
      }
      setNotice(`Created ${res.created} jobs for tag '${batchTag}'.`);
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleCancelRun = async (runId: string) => {
    if (!baseUrl) return;
    await apiFetch(baseUrl, `/api/automation/runs/${runId}/cancel`, {
      method: "POST",
    });
  };

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        <div className="flex gap-2 border-b border-slate-800 pb-2">
          {(
            [
              ["quick", "Quick Action"],
              ["batch", "Scenario Batch"],
              ["jobs", "Job List"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setSubTab(id)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                subTab === id
                  ? "bg-blue-600 text-white"
                  : "bg-slate-900 text-slate-300 hover:bg-slate-800"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {notice && (
          <div className="rounded-lg border border-blue-500/30 bg-blue-950/30 px-3 py-2 text-xs text-blue-300">
            {notice}
          </div>
        )}

        {subTab === "quick" && (
          <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-slate-400">
                Select Action
                <select
                  value={action}
                  onChange={(e) => setAction(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                >
                  {ACTION_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </label>

              <div className="grid grid-cols-2 gap-2">
                <label className="block text-slate-400">
                  Concurrency
                  <input
                    type="number"
                    min={1}
                    max={8}
                    value={concurrency}
                    onChange={(e) => setConcurrency(Number(e.target.value))}
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                  />
                </label>
                <label className="flex items-center gap-2 pt-5 text-slate-300">
                  <input
                    type="checkbox"
                    checked={autoStop}
                    onChange={(e) => setAutoStop(e.target.checked)}
                  />
                  Auto Stop Container
                </label>
              </div>
            </div>

            <label className="block text-slate-400">
              UID List (comma or newline separated)
              <textarea
                rows={3}
                value={uidsText}
                onChange={(e) => setUidsText(e.target.value)}
                placeholder="61599900011122, 61599900011123"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-mono text-slate-100"
              />
            </label>

            {["single_listing", "list_marketplace_share", "list_group_share", "discussion_group"].includes(action) && (
              <div className="grid grid-cols-2 gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:grid-cols-4">
                <label className="text-slate-400">
                  Property ID (optional)
                  <input
                    value={propertyId}
                    onChange={(e) => setPropertyId(e.target.value)}
                    placeholder="Random"
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  />
                </label>
                <label className="text-slate-400">
                  Transaction
                  <select
                    value={transactionType}
                    onChange={(e) => setTransactionType(e.target.value)}
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  >
                    <option value="rental">Rental</option>
                    <option value="sale">Sale</option>
                    <option value="transfer">Transfer</option>
                  </select>
                </label>
                <label className="text-slate-400">
                  Group Count
                  <input
                    type="number"
                    value={targetCount}
                    onChange={(e) => setTargetCount(Number(e.target.value))}
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  />
                </label>
                <label className="text-slate-400">
                  Location
                  <input
                    value={location}
                    onChange={(e) => setLocation(e.target.value)}
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  />
                </label>
                <label className="col-span-full flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={useAi}
                    onChange={(e) => setUseAi(e.target.checked)}
                  />
                  Use Gemini AI to rewrite content
                </label>
              </div>
            )}

            {(action === "scroll_feed" || action === "reel_interactions") && (
              <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                <label className="text-slate-400">
                  Duration (seconds)
                  <input
                    type="number"
                    value={durationSec}
                    onChange={(e) => setDurationSec(Number(e.target.value))}
                    className="ml-2 w-24 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  />
                </label>
              </div>
            )}

            {action === "join_group" && (
              <div className="grid grid-cols-2 gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                <label className="text-slate-400">
                  Group Search Keyword
                  <input
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  />
                </label>
                <label className="text-slate-400">
                  Groups to Join
                  <input
                    type="number"
                    value={targetCount}
                    onChange={(e) => setTargetCount(Number(e.target.value))}
                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  />
                </label>
              </div>
            )}

            <button
              disabled={!sidecarOnline}
              onClick={handleQuickRun}
              className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 font-medium text-white hover:bg-blue-500 disabled:opacity-50"
            >
              <Play size={14} />
              Run Action Now
            </button>
          </div>
        )}

        {subTab === "batch" && (
          <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <div className="grid grid-cols-2 gap-3">
              <label className="text-slate-400">
                Batch Tag
                <input
                  value={batchTag}
                  onChange={(e) => setBatchTag(e.target.value)}
                  className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Concurrency
                <input
                  type="number"
                  value={concurrency}
                  onChange={(e) => setConcurrency(Number(e.target.value))}
                  className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
                />
              </label>
            </div>
            <textarea
              rows={2}
              value={batchUidsText}
              onChange={(e) => setBatchUidsText(e.target.value)}
              placeholder="UID list..."
              className="w-full rounded border border-slate-700 bg-slate-950 p-2.5 font-mono text-slate-100"
            />
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-slate-300">Execution Steps</span>
                <button
                  onClick={() =>
                    setBatchSteps((s) => [...s, { action: "scroll_feed", params: {} }])
                  }
                  className="flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-slate-200 hover:bg-slate-700"
                >
                  <Plus size={12} /> Add Step
                </button>
              </div>
              {batchSteps.map((st, idx) => (
                <div
                  key={idx}
                  className="flex items-center gap-2 rounded border border-slate-800 bg-slate-950/70 p-2"
                >
                  <span className="w-6 text-center text-slate-500">#{idx + 1}</span>
                  <select
                    value={st.action}
                    onChange={(e) => {
                      const next = [...batchSteps];
                      next[idx] = { ...next[idx], action: e.target.value };
                      setBatchSteps(next);
                    }}
                    className="flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
                  >
                    {ACTION_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                  <button
                    onClick={() =>
                      setBatchSteps((s) => s.filter((_, i) => i !== idx))
                    }
                    className="p-1 text-slate-400 hover:text-rose-400"
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              ))}
            </div>
            <div className="flex gap-2">
              <button
                onClick={() => handleCreateAndRunBatch(false)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-slate-200 hover:bg-slate-700"
              >
                Save Batch
              </button>
              <button
                onClick={() => handleCreateAndRunBatch(true)}
                className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 font-medium text-white hover:bg-blue-500"
              >
                <Play size={14} /> Create & Run Now
              </button>
            </div>
          </div>
        )}

        {subTab === "jobs" && (
          <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
            <div className="flex items-center justify-between gap-2">
              <div className="flex gap-2">
                <input
                  value={filterTag}
                  onChange={(e) => setFilterTag(e.target.value)}
                  placeholder="Filter by tag..."
                  className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-100"
                />
                <button
                  onClick={loadJobs}
                  className="rounded border border-slate-700 bg-slate-800 p-1.5 text-slate-200"
                >
                  <RefreshCw size={13} />
                </button>
              </div>
              <button
                onClick={async () => {
                  if (!baseUrl) return;
                  await apiFetch(baseUrl, "/api/automation/jobs/reset", {
                    method: "POST",
                    body: JSON.stringify({ tag: filterTag || null, failed_only: true }),
                  });
                  loadJobs();
                }}
                className="flex items-center gap-1 rounded bg-amber-600/20 px-2.5 py-1 text-amber-300"
              >
                <RotateCcw size={12} /> Reset Failed
              </button>
            </div>
            <div className="max-h-80 overflow-y-auto">
              <table className="w-full text-left">
                <thead className="border-b border-slate-800 text-slate-400">
                  <tr>
                    <th className="py-1.5">Tag</th>
                    <th className="py-1.5">UID</th>
                    <th className="py-1.5">Status</th>
                    <th className="py-1.5">Error</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {jobs.map((j) => (
                    <tr key={j.id}>
                      <td className="py-1.5 text-slate-300">{j.group_tag}</td>
                      <td className="py-1.5 font-mono text-slate-200">{j.account_uid}</td>
                      <td className="py-1.5 text-slate-300">{j.status}</td>
                      <td className="py-1.5 max-w-[200px] truncate text-rose-400">
                        {j.result_message || "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      <div className="space-y-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-300">
            Live Monitor ({runs.length})
          </h3>
          <div className="space-y-2 max-h-[260px] overflow-y-auto">
            {runs.map((r) => {
              const active = r.status === "running" || r.status === "pending";
              const total = r.progress.total || 0;
              const done = r.progress.completed + r.progress.failed;
              const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
              const isSelected = selectedRunId === r.run_id;
              const elapsedSec = r.started_at
                ? Math.max(
                    0,
                    Math.round(
                      ((r.finished_at ? Date.parse(r.finished_at) : Date.now()) -
                        Date.parse(r.started_at)) /
                        1000
                    )
                  )
                : 0;

              return (
                <div
                  key={r.run_id}
                  onClick={() =>
                    setSelectedRunId((cur) => (cur === r.run_id ? null : r.run_id))
                  }
                  className={`cursor-pointer rounded-lg border p-3 text-xs transition-colors ${
                    isSelected
                      ? "border-blue-500/70 bg-blue-950/30"
                      : "border-slate-800 bg-slate-950/70 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium text-slate-100">
                      {r.title}
                    </span>
                    {active && (
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          handleCancelRun(r.run_id);
                        }}
                        className="flex shrink-0 items-center gap-1 rounded bg-rose-600/20 px-2 py-0.5 text-rose-300 hover:bg-rose-600/30"
                      >
                        <Ban size={11} /> Cancel
                      </button>
                    )}
                  </div>

                  <div className="mt-1 flex items-center justify-between text-[11px] text-slate-400">
                    <span>
                      {r.status} · {r.progress.completed}/{total} (fail:{" "}
                      {r.progress.failed})
                    </span>
                    <span>{elapsedSec}s</span>
                  </div>

                  {total > 0 && (
                    <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                      <div
                        className={`h-full transition-all ${
                          r.status === "failed"
                            ? "bg-rose-500"
                            : r.status === "finished"
                            ? "bg-emerald-500"
                            : "bg-blue-500"
                        }`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  )}

                  {r.progress.active_uids && r.progress.active_uids.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {r.progress.active_uids.map((uid) => (
                        <span
                          key={uid}
                          className="rounded bg-sky-500/15 px-1.5 py-0.5 font-mono text-[10px] text-sky-300"
                        >
                          {uid}
                        </span>
                      ))}
                    </div>
                  )}

                  {r.error && (
                    <div className="mt-1.5 rounded bg-rose-950/50 px-2 py-1 text-[11px] text-rose-300">
                      {r.error}
                    </div>
                  )}
                </div>
              );
            })}
            {runs.length === 0 && (
              <p className="text-xs text-slate-500">No active or recent runs yet.</p>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              SSE Log Details {selectedRunId ? `(${selectedRunId})` : "(All)"}
            </h3>
            {selectedRunId && (
              <button
                onClick={() => setSelectedRunId(null)}
                className="text-[11px] text-blue-400 hover:underline"
              >
                Show All
              </button>
            )}
          </div>
          <div className="max-h-[260px] space-y-1 overflow-y-auto rounded-lg bg-slate-950 p-2.5 font-mono text-[11px]">
            {(selectedRunId
              ? logs.filter((l) => l.run_id === selectedRunId)
              : logs
            )
              .slice(0, 80)
              .map((l, idx) => (
                <div
                  key={idx}
                  className={
                    l.level === "error"
                      ? "text-rose-400"
                      : l.level === "warning"
                      ? "text-amber-300"
                      : "text-slate-300"
                  }
                >
                  <span className="text-slate-500">
                    [{l.timestamp.slice(11, 19)}]
                  </span>{" "}
                  {l.uid && <span className="text-sky-400">[{l.uid}]</span>}{" "}
                  {l.message}
                </div>
              ))}
            {logs.length === 0 && (
              <p className="text-slate-500">No realtime logs yet...</p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

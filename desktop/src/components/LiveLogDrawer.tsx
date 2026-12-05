import { X, Trash2, Ban } from "lucide-react";
import type { LogLineEvent, ManagedRun } from "../lib/sse";

interface LiveLogDrawerProps {
  open: boolean;
  onClose: () => void;
  runs: ManagedRun[];
  logs: LogLineEvent[];
  onClearLogs: () => void;
  onCancelRun: (runId: string) => void;
}

export function LiveLogDrawer({
  open,
  onClose,
  runs,
  logs,
  onClearLogs,
  onCancelRun,
}: LiveLogDrawerProps) {
  if (!open) return null;

  return (
    <div className="fixed inset-x-0 bottom-8 z-40 flex h-80 flex-col border-t border-slate-700 bg-slate-950/95 shadow-2xl backdrop-blur">
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2">
        <div className="flex items-center gap-3">
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Background Runs & Live SSE Logs
          </span>
          <span className="rounded bg-slate-800 px-2 py-0.5 text-xs text-slate-400">
            {runs.length} runs
          </span>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={onClearLogs}
            className="flex items-center gap-1 rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <Trash2 size={13} />
            Clear logs
          </button>
          <button
            onClick={onClose}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <X size={16} />
          </button>
        </div>
      </div>

      <div className="grid flex-1 grid-cols-1 divide-y divide-slate-800 overflow-hidden md:grid-cols-2 md:divide-x md:divide-y-0">
        <div className="overflow-y-auto p-3 space-y-2">
          {runs.length === 0 ? (
            <p className="text-xs text-slate-500">No background tasks yet.</p>
          ) : (
            runs.map((r) => {
              const isActive = r.status === "running" || r.status === "pending";
              return (
                <div
                  key={r.run_id}
                  className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-900/70 px-3 py-2 text-xs"
                >
                  <div className="min-w-0">
                    <div className="truncate font-medium text-slate-100">{r.title}</div>
                    <div className="text-slate-400">
                      {r.status} · {r.progress.completed}/{r.progress.total} (fail:{" "}
                      {r.progress.failed})
                    </div>
                  </div>
                  {isActive && (
                    <button
                      onClick={() => onCancelRun(r.run_id)}
                      className="ml-2 flex shrink-0 items-center gap-1 rounded bg-rose-600/20 px-2 py-1 text-rose-400 hover:bg-rose-600/30"
                    >
                      <Ban size={12} />
                      Cancel
                    </button>
                  )}
                </div>
              );
            })
          )}
        </div>

        <div className="overflow-y-auto bg-slate-950 p-3 font-mono text-[11px] space-y-1">
          {logs.length === 0 ? (
            <p className="text-slate-500">Waiting for SSE events...</p>
          ) : (
            logs.map((l, idx) => (
              <div key={idx} className="text-slate-300">
                <span className="text-slate-500">[{l.timestamp.slice(11, 19)}]</span>{" "}
                {l.uid && <span className="text-sky-400">[{l.uid}]</span>} {l.message}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

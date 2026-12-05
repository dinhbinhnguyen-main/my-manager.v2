import { Activity, Cpu, Globe, Terminal } from "lucide-react";
import type { SidecarConfig } from "../lib/tauri";
import type { DashboardSummary } from "../lib/api";

interface StatusBarProps {
  sidecar: SidecarConfig | null;
  sseConnected: boolean;
  summary: DashboardSummary | null;
  osName: string;
  activeRunsCount: number;
  onOpenLogs: () => void;
}

export function StatusBar({
  sidecar,
  sseConnected,
  summary,
  osName,
  activeRunsCount,
  onOpenLogs,
}: StatusBarProps) {
  const status = sidecar?.status ?? "starting";
  const isOnline = status === "online";

  return (
    <footer className="flex h-8 shrink-0 items-center justify-between border-t border-slate-800 bg-slate-900 px-3 text-xs text-slate-300">
      <div className="flex items-center gap-4">
        <div className="flex items-center gap-1.5">
          <span
            className={`h-2 w-2 rounded-full ${
              isOnline
                ? "bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.8)]"
                : status === "python_missing" || status === "error"
                ? "bg-rose-500"
                : "animate-pulse bg-amber-400"
            }`}
          />
          <span className="font-medium">
            Sidecar:{" "}
            {isOnline
              ? `Online (:${sidecar?.port ?? 8765})`
              : status === "python_missing"
              ? "Python Not Found"
              : status === "error"
              ? "Launch Error"
              : "Connecting..."}
          </span>
        </div>

        <div className="flex items-center gap-1 text-slate-400">
          <Activity size={12} className={sseConnected ? "text-emerald-400" : "text-slate-500"} />
          <span>SSE: {sseConnected ? "Live" : "Off"}</span>
        </div>

        <div className="hidden items-center gap-1 text-slate-400 sm:flex">
          <Cpu size={12} />
          <span>OS: {osName}</span>
        </div>
      </div>

      <div className="flex items-center gap-4">
        <span>
          Containers:{" "}
          <strong className="text-slate-100">
            {summary?.containers.running ?? 0}/{summary?.containers.max ?? 0}
          </strong>
        </span>

        <span className="flex items-center gap-1">
          <Globe size={12} className="text-sky-400" />
          Proxies:{" "}
          <strong className="text-slate-100">
            {summary?.proxies.available ?? 0}/{summary?.proxies.total ?? 0}
          </strong>
        </span>

        <button
          onClick={onOpenLogs}
          className="flex items-center gap-1.5 rounded bg-slate-800 px-2 py-0.5 text-slate-200 hover:bg-slate-700"
        >
          <Terminal size={12} />
          <span>Runs ({activeRunsCount})</span>
        </button>
      </div>
    </footer>
  );
}

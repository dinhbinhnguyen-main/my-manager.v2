import { useEffect, useState } from "react";
import { RefreshCw, FolderOpen } from "lucide-react";
import { Sidebar, type NavTab } from "./components/Sidebar";
import { StatusBar } from "./components/StatusBar";
import { LiveLogDrawer } from "./components/LiveLogDrawer";
import { OverviewPage } from "./pages/OverviewPage";
import { AccountsPage } from "./pages/AccountsPage";
import { DevicesPage } from "./pages/DevicesPage";
import { AutomationPage } from "./pages/AutomationPage";
import { ProductsPage } from "./pages/ProductsPage";
import { SettingsProxiesPage } from "./pages/SettingsProxiesPage";
import {
  checkHostEnvironment,
  getSidecarConfig,
  isTauriRuntime,
  listenSidecarStatus,
  openInFileManager,
  restartSidecar,
  setPythonPath,
  type HostEnvironmentReport,
  type SidecarConfig,
} from "./lib/tauri";
import { apiFetch, type DashboardSummary, type HealthResponse } from "./lib/api";
import { useSidecarSSE } from "./lib/sse";

export function App() {
  const [activeTab, setActiveTab] = useState<NavTab>("overview");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [prefillPropertyId, setPrefillPropertyId] = useState<string | null>(null);

  const [sidecar, setSidecar] = useState<SidecarConfig | null>(null);
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [hostEnv, setHostEnv] = useState<HostEnvironmentReport | null>(null);

  const [manualPython, setManualPython] = useState("");
  const [pythonErr, setPythonErr] = useState<string | null>(null);

  useEffect(() => {
    let unlisten: (() => void) | undefined;

    getSidecarConfig().then((cfg) => {
      setSidecar(cfg);
    });

    listenSidecarStatus((cfg) => {
      setSidecar(cfg);
    }).then((fn) => {
      unlisten = fn;
    });

    if (isTauriRuntime()) {
      checkHostEnvironment().then(setHostEnv).catch(() => {});
    }

    return () => {
      if (unlisten) unlisten();
    };
  }, []);

  const sidecarOnline = sidecar?.status === "online";
  const baseUrl = sidecar?.base_url ?? null;
  const { connected: sseConnected, runs, logs, clearLogs } = useSidecarSSE(
    baseUrl,
    sidecarOnline
  );

  useEffect(() => {
    if (!sidecarOnline || !baseUrl) return;
    let cancelled = false;

    const load = async () => {
      try {
        const [h, s] = await Promise.all([
          apiFetch<HealthResponse>(baseUrl, "/api/health"),
          apiFetch<DashboardSummary>(baseUrl, "/api/dashboard/summary"),
        ]);
        if (!cancelled) {
          setHealth(h);
          setSummary(s);
        }
      } catch {
        // ignore transient errors while reconnecting
      }
    };

    load();
    const id = window.setInterval(load, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, [sidecarOnline, baseUrl]);

  const handleSavePython = async () => {
    setPythonErr(null);
    try {
      const cfg = await setPythonPath(manualPython.trim());
      setSidecar(cfg);
    } catch (e) {
      setPythonErr(String(e));
    }
  };

  const handleCancelRun = async (runId: string) => {
    if (!baseUrl) return;
    await apiFetch(baseUrl, `/api/automation/runs/${runId}/cancel`, {
      method: "POST",
    });
  };

  const activeRunsCount = runs.filter(
    (r) => r.status === "running" || r.status === "pending"
  ).length;

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-slate-950 text-slate-100">
      <div className="flex flex-1 overflow-hidden">
        <Sidebar
          activeTab={activeTab}
          onSelect={setActiveTab}
          collapsed={sidebarCollapsed}
          onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        />

        <main className="flex-1 overflow-y-auto p-6">
          {sidecar?.status === "python_missing" && (
            <div className="mb-6 rounded-xl border border-amber-500/40 bg-amber-950/30 p-4">
              <h2 className="text-sm font-semibold text-amber-300">
                Conda environment `my-manager.v2` not found
              </h2>
              <p className="mt-1 text-xs text-slate-300">
                Enter the path to the Python executable in your Conda environment:
              </p>
              <div className="mt-3 flex gap-2">
                <input
                  value={manualPython}
                  onChange={(e) => setManualPython(e.target.value)}
                  placeholder="/path/to/miniconda3/envs/my-manager.v2/bin/python"
                  className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
                />
                <button
                  onClick={handleSavePython}
                  className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500"
                >
                  Save & Launch
                </button>
              </div>
              {pythonErr && <p className="mt-2 text-xs text-rose-400">{pythonErr}</p>}
            </div>
          )}

          <div className="mb-6 flex items-center justify-between">
            <div>
              <h1 className="text-xl font-bold tracking-tight text-white">
                {activeTab === "overview" && "Overview & Rotation"}
                {activeTab === "accounts" && "Account Management"}
                {activeTab === "devices" && "Devices & Scrcpy"}
                {activeTab === "automation" && "Automation & Live Monitor"}
                {activeTab === "products" && "Real Estate & Gemini AI"}
                {activeTab === "settings" && "Proxies & Settings"}
              </h1>
              <p className="text-xs text-slate-400">
                Sidecar: {sidecar?.base_url ?? "..."} · Base: {sidecar?.base_dir ?? "."}
              </p>
            </div>
            <div className="flex items-center gap-2">
              {isTauriRuntime() && sidecar?.base_dir && (
                <button
                  onClick={() => openInFileManager(`${sidecar.base_dir}/logs`)}
                  className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
                >
                  <FolderOpen size={14} />
                  Open Logs
                </button>
              )}
              {isTauriRuntime() && (
                <button
                  onClick={() => restartSidecar().then(setSidecar)}
                  className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
                >
                  <RefreshCw size={14} />
                  Restart Sidecar
                </button>
              )}
            </div>
          </div>

          {activeTab === "overview" && (
            <OverviewPage
              baseUrl={baseUrl}
              sidecarOnline={sidecarOnline}
              summary={summary}
              health={health}
              activeRunsCount={activeRunsCount}
              sseConnected={sseConnected}
              onRunStarted={() => setLogsOpen(true)}
            />
          )}

          {activeTab === "accounts" && (
            <AccountsPage
              baseUrl={baseUrl}
              sidecarOnline={sidecarOnline}
              onRunStarted={() => setLogsOpen(true)}
            />
          )}

          {activeTab === "devices" && (
            <DevicesPage
              baseUrl={baseUrl}
              sidecarOnline={sidecarOnline}
              onRunStarted={() => setLogsOpen(true)}
            />
          )}

          {activeTab === "automation" && (
            <AutomationPage
              baseUrl={baseUrl}
              sidecarOnline={sidecarOnline}
              runs={runs}
              logs={logs}
              prefillPropertyId={prefillPropertyId}
              onRunStarted={() => setLogsOpen(true)}
            />
          )}

          {activeTab === "products" && (
            <ProductsPage
              baseUrl={baseUrl}
              sidecarOnline={sidecarOnline}
              onUseForPosting={(pid) => {
                setPrefillPropertyId(pid);
                setActiveTab("automation");
              }}
            />
          )}

          {activeTab === "settings" && (
            <SettingsProxiesPage
              baseUrl={baseUrl}
              sidecarOnline={sidecarOnline}
              hostEnv={hostEnv}
            />
          )}
        </main>
      </div>

      <StatusBar
        sidecar={sidecar}
        sseConnected={sseConnected}
        summary={summary}
        osName={hostEnv?.os || health?.os || "..."}
        activeRunsCount={activeRunsCount}
        onOpenLogs={() => setLogsOpen((o) => !o)}
      />

      <LiveLogDrawer
        open={logsOpen}
        onClose={() => setLogsOpen(false)}
        runs={runs}
        logs={logs}
        onClearLogs={clearLogs}
        onCancelRun={handleCancelRun}
      />
    </div>
  );
}

export default App;

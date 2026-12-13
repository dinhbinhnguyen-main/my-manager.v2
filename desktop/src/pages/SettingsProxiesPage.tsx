import { useEffect, useState } from "react";
import {
  Plus,
  Trash2,
  RefreshCw,
  Unlock,
  Save,
  CheckCircle2,
  AlertTriangle,
  Sparkles,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import { Modal } from "../components/Modal";
import type { HostEnvironmentReport } from "../lib/tauri";

interface ProxyRow {
  id: number;
  name: string | null;
  url: string;
  status: string;
  assigned_account_uid: string | null;
  current_proxy_http: string | null;
}

interface AIModelOption {
  id: string;
  display_name: string;
  group: string;
}

interface AITestResult {
  ok: boolean;
  model_used: string;
  fallback_triggered: boolean;
  latency_ms: number;
  sample_title: string;
  sample_description: string;
  error: string | null;
}

interface SettingsProxiesPageProps {
  baseUrl: string | null;
  sidecarOnline: boolean;
  hostEnv: HostEnvironmentReport | null;
}

const SETTING_KEYS = [
  { key: "gemini_api_key", label: "Gemini API Key", type: "password" },
  { key: "usb4g_proxy_api_key", label: "USB4G Proxy API Key (x-api-key)", type: "password" },
  { key: "crm_server_url", label: "CRM Server URL", type: "text" },
  { key: "redroid_adb_host", label: "Redroid ADB Host (127.0.0.1 / LAN IP)", type: "text" },
  { key: "max_concurrent_containers", label: "Max Concurrent Containers", type: "text" },
  { key: "contact_name", label: "Contact Name", type: "text" },
  { key: "contact_phone", label: "Contact Phone", type: "text" },
  { key: "contact_telegram", label: "Contact Telegram", type: "text" },
];

const AI_MODEL_FIELDS = [
  { key: "gemini_model", label: "Primary Text Model", fallbackDefault: "gemini-3.8-flash" },
  { key: "gemini_vision_model", label: "Vision Multimodal Model", fallbackDefault: "gemini-4-hydrogen" },
  { key: "gemini_fallback_model", label: "Fallback Model (429/503)", fallbackDefault: "gemini-3.5-flash-lite" },
];

export function SettingsProxiesPage({
  baseUrl,
  sidecarOnline,
  hostEnv,
}: SettingsProxiesPageProps) {
  const [proxies, setProxies] = useState<ProxyRow[]>([]);
  const [settings, setSettings] = useState<Record<string, string>>({});
  const [aiModels, setAiModels] = useState<AIModelOption[]>([]);
  const [aiModelSource, setAiModelSource] = useState<string>("");
  const [aiTesting, setAiTesting] = useState(false);
  const [aiTestResult, setAiTestResult] = useState<AITestResult | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [proxyName, setProxyName] = useState("Proxy");
  const [urlsText, setUrlsText] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  const loadAiModels = async (refresh = false) => {
    if (!baseUrl || !sidecarOnline) return;
    try {
      const mRes = await apiFetch<{ items: AIModelOption[]; source: string; error?: string | null }>(
        baseUrl,
        `/api/ai/models?refresh=${refresh}`
      );
      setAiModels(mRes.items || []);
      setAiModelSource(mRes.source || "");
      if (refresh && mRes.error) {
        setNotice(`AI model refresh note: ${mRes.error}`);
      }
    } catch (e) {
      setNotice(String(e));
    }
  };

  const loadAll = async () => {
    if (!baseUrl || !sidecarOnline) return;
    try {
      const [pRes, sRes] = await Promise.all([
        apiFetch<{ items: ProxyRow[] }>(baseUrl, "/api/proxies"),
        apiFetch<{ settings: Record<string, string> }>(baseUrl, "/api/settings"),
      ]);
      setProxies(pRes.items);
      setSettings(sRes.settings);
      await loadAiModels(false);
    } catch (e) {
      setNotice(String(e));
    }
  };

  useEffect(() => {
    loadAll();
  }, [baseUrl, sidecarOnline]);

  const handleAddProxies = async () => {
    if (!baseUrl || !urlsText.trim()) return;
    try {
      const res = await apiFetch<{ created: number }>(baseUrl, "/api/proxies", {
        method: "POST",
        body: JSON.stringify({ name: proxyName.trim() || "Proxy", urls_text: urlsText }),
      });
      setNotice(`Added ${res.created} proxies.`);
      setAddOpen(false);
      setUrlsText("");
      loadAll();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleTestRotate = async (id: number) => {
    if (!baseUrl) return;
    setNotice("Testing IP rotation...");
    try {
      const res = await apiFetch<{ ok: boolean; message: string }>(
        baseUrl,
        `/api/proxies/${id}/test-rotate`,
        { method: "POST" }
      );
      setNotice(
        res.ok ? `Proxy #${id} rotated OK: ${res.message}` : `Proxy #${id}: ${res.message}`
      );
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleReleaseStale = async (all: boolean) => {
    if (!baseUrl) return;
    const res = await apiFetch<{ released: number }>(
      baseUrl,
      `/api/proxies/release-stale?all_proxies=${all}`,
      { method: "POST" }
    );
    setNotice(`Released ${res.released} proxies back to available.`);
    loadAll();
  };

  const handleSaveSettings = async () => {
    if (!baseUrl) return;
    await apiFetch(baseUrl, "/api/settings", {
      method: "PUT",
      body: JSON.stringify({ settings }),
    });
    setNotice("System settings saved.");
  };

  const handleTestAi = async () => {
    if (!baseUrl) return;
    setAiTesting(true);
    setAiTestResult(null);
    try {
      const res = await apiFetch<AITestResult>(baseUrl, "/api/ai/test", {
        method: "POST",
        body: JSON.stringify({
          model: settings.gemini_model || undefined,
          is_rental: true,
        }),
      });
      setAiTestResult(res);
    } catch (e) {
      setNotice(String(e));
    } finally {
      setAiTesting(false);
    }
  };

  return (
    <div className="space-y-6">
      {notice && (
        <div className="rounded-lg border border-blue-500/30 bg-blue-950/30 px-3 py-2 text-xs text-blue-300">
          {notice}
        </div>
      )}

      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h2 className="text-sm font-semibold text-white">
            Rotating Proxies ({proxies.length})
          </h2>
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => handleReleaseStale(false)}
              className="flex items-center gap-1 rounded-lg border border-amber-500/30 bg-amber-950/30 px-2.5 py-1.5 text-xs text-amber-300 hover:bg-amber-900/40"
            >
              <Unlock size={13} /> Release Stale
            </button>
            <button
              onClick={() => handleReleaseStale(true)}
              className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-700"
            >
              Release All
            </button>
            <button
              onClick={() => setAddOpen(true)}
              className="flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500"
            >
              <Plus size={13} /> Add Proxy
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 text-slate-400">
              <tr>
                <th className="py-2">ID</th>
                <th className="py-2">Name</th>
                <th className="py-2">Status</th>
                <th className="py-2">Assigned UID</th>
                <th className="py-2">URL</th>
                <th className="py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {proxies.map((p) => (
                <tr key={p.id}>
                  <td className="py-2 font-mono text-slate-400">#{p.id}</td>
                  <td className="py-2 text-slate-200">{p.name || "—"}</td>
                  <td className="py-2">
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] ${
                        p.status === "available"
                          ? "bg-emerald-500/20 text-emerald-300"
                          : "bg-amber-500/20 text-amber-300"
                      }`}
                    >
                      {p.status}
                    </span>
                  </td>
                  <td className="py-2 font-mono text-slate-300">
                    {p.assigned_account_uid || "—"}
                  </td>
                  <td className="py-2 max-w-[260px] truncate font-mono text-slate-400">
                    {p.url}
                  </td>
                  <td className="py-2 text-right">
                    <div className="inline-flex gap-1">
                      <button
                        onClick={() => handleTestRotate(p.id)}
                        title="Test IP rotation"
                        className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-sky-400"
                      >
                        <RefreshCw size={13} />
                      </button>
                      <button
                        onClick={async () => {
                          if (!baseUrl) return;
                          await apiFetch(baseUrl, `/api/proxies/${p.id}`, {
                            method: "DELETE",
                          });
                          loadAll();
                        }}
                        title="Delete"
                        className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-400"
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">System Settings</h2>
            <button
              onClick={handleSaveSettings}
              className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-500"
            >
              <Save size={13} /> Save Settings
            </button>
          </div>
          <div className="space-y-2.5">
            {SETTING_KEYS.map((item) => (
              <label key={item.key} className="block text-slate-400">
                {item.label}
                <input
                  type={item.type}
                  value={settings[item.key] || ""}
                  onChange={(e) =>
                    setSettings((s) => ({ ...s, [item.key]: e.target.value }))
                  }
                  className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-slate-100"
                />
              </label>
            ))}
          </div>

          <div className="mt-5 border-t border-slate-800 pt-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-xs font-semibold text-white">
                  Gemini AI Models {aiModelSource ? `(${aiModelSource})` : ""}
                </h3>
                <p className="text-[11px] text-slate-400">
                  Select from live API models or enter a custom model ID.
                </p>
              </div>
              <div className="flex gap-2">
                <button
                  onClick={() => loadAiModels(true)}
                  className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                >
                  <RefreshCw size={12} /> Refresh Models
                </button>
                <button
                  onClick={handleTestAi}
                  disabled={aiTesting}
                  className="flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-950/40 px-2.5 py-1 text-[11px] font-medium text-indigo-300 hover:bg-indigo-900/50 disabled:opacity-50"
                >
                  <Sparkles size={12} /> {aiTesting ? "Testing..." : "Test AI"}
                </button>
              </div>
            </div>

            <div className="space-y-2.5">
              {AI_MODEL_FIELDS.map((field) => {
                const currentVal = settings[field.key] || field.fallbackDefault;
                const hasInList = aiModels.some((m) => m.id === currentVal);
                return (
                  <div key={field.key} className="space-y-1">
                    <label className="block text-slate-400">{field.label}</label>
                    <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                      <select
                        value={hasInList ? currentVal : "__custom__"}
                        onChange={(e) => {
                          if (e.target.value !== "__custom__") {
                            setSettings((s) => ({ ...s, [field.key]: e.target.value }));
                          }
                        }}
                        className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-slate-100"
                      >
                        {!hasInList && (
                          <option value="__custom__">Custom ({currentVal})</option>
                        )}
                        {aiModels.map((m) => (
                          <option key={m.id} value={m.id}>
                            [{m.group}] {m.id}
                          </option>
                        ))}
                      </select>
                      <input
                        type="text"
                        value={currentVal}
                        onChange={(e) =>
                          setSettings((s) => ({ ...s, [field.key]: e.target.value }))
                        }
                        placeholder={field.fallbackDefault}
                        className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-slate-100"
                      />
                    </div>
                  </div>
                );
              })}
            </div>

            {aiTestResult && (
              <div
                className={`mt-3 rounded-lg border p-3 text-[11px] ${
                  aiTestResult.ok
                    ? "border-emerald-500/30 bg-emerald-950/20 text-emerald-200"
                    : "border-rose-500/30 bg-rose-950/20 text-rose-200"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 font-semibold">
                  <span>
                    {aiTestResult.ok ? "AI Test Passed" : "AI Test Failed"} — Model:{" "}
                    <span className="font-mono">{aiTestResult.model_used}</span>
                    {aiTestResult.fallback_triggered ? " (Fallback)" : ""}
                  </span>
                  <span className="font-mono text-slate-300">
                    {aiTestResult.latency_ms} ms
                  </span>
                </div>
                {aiTestResult.error ? (
                  <p className="mt-1 text-rose-300">{aiTestResult.error}</p>
                ) : (
                  <div className="mt-2 space-y-1 text-slate-200">
                    <p className="font-medium text-white">{aiTestResult.sample_title}</p>
                    <p className="whitespace-pre-line text-slate-300">
                      {aiTestResult.sample_description}
                    </p>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h2 className="mb-3 text-sm font-semibold text-white">
            Host Diagnostics ({hostEnv?.os || "browser"})
          </h2>
          {hostEnv ? (
            <div className="space-y-2">
              {hostEnv.tools.map((t) => (
                <div
                  key={t.name}
                  className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
                >
                  <div className="flex items-center gap-2">
                    {t.available ? (
                      <CheckCircle2 size={14} className="text-emerald-400" />
                    ) : (
                      <AlertTriangle size={14} className="text-amber-400" />
                    )}
                    <span className="font-medium text-slate-100">{t.name}</span>
                  </div>
                  <span className="truncate max-w-[240px] text-slate-400">
                    {t.version || t.detail || "Missing"}
                  </span>
                </div>
              ))}
              <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs text-slate-300">
                Docker Daemon:{" "}
                <strong
                  className={
                    hostEnv.docker_daemon_running ? "text-emerald-400" : "text-rose-400"
                  }
                >
                  {hostEnv.docker_daemon_running ? "Running" : "Stopped"}
                </strong>
              </div>
            </div>
          ) : (
            <p className="text-xs text-slate-500">
              Run in Tauri Desktop to view host system tool diagnostics.
            </p>
          )}
        </div>
      </div>

      <Modal open={addOpen} title="Add Rotating Proxy" onClose={() => setAddOpen(false)}>
        <div className="space-y-3 text-xs">
          <input
            value={proxyName}
            onChange={(e) => setProxyName(e.target.value)}
            placeholder="Proxy name prefix"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <textarea
            rows={5}
            value={urlsText}
            onChange={(e) => setUrlsText(e.target.value)}
            placeholder="One proxyxoay.shop API URL per line..."
            className="w-full rounded border border-slate-700 bg-slate-950 p-2.5 font-mono text-slate-100"
          />
          <div className="flex justify-end gap-2">
            <button
              onClick={() => setAddOpen(false)}
              className="rounded border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              onClick={handleAddProxies}
              className="rounded bg-blue-600 px-3 py-1.5 font-medium text-white"
            >
              Add Proxies
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}

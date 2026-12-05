import { useEffect, useState } from "react";
import {
  Play,
  Square,
  Monitor,
  MonitorOff,
  LayoutGrid,
  KeyboardOff,
  ClipboardPaste,
  Camera,
  Package,
  RefreshCw,
  Plus,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import { Modal } from "../components/Modal";

interface DeviceItem {
  container_id: string;
  container_name: string;
  adb_port: number;
  account_uid: string | null;
  live_status: string;
  scrcpy_open: boolean;
  scrcpy_pids: number[];
}

interface DevicesPageProps {
  baseUrl: string | null;
  sidecarOnline: boolean;
  onRunStarted: () => void;
}

export function DevicesPage({
  baseUrl,
  sidecarOnline,
  onRunStarted,
}: DevicesPageProps) {
  const [devices, setDevices] = useState<DeviceItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [dumpPreview, setDumpPreview] = useState<{
    port: number;
    image_url: string;
    xml_path: string;
  } | null>(null);
  const [pasteTarget, setPasteTarget] = useState<number | null>(null);
  const [pasteText, setPasteText] = useState("");
  const [createUid, setCreateUid] = useState("");
  const [createOpen, setCreateOpen] = useState(false);

  const loadDevices = async () => {
    if (!baseUrl || !sidecarOnline) return;
    setLoading(true);
    try {
      const data = await apiFetch<{ items: DeviceItem[] }>(baseUrl, "/api/devices");
      setDevices(data.items);
    } catch (e) {
      setNotice(String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadDevices();
  }, [baseUrl, sidecarOnline]);

  const callDeviceAction = async (path: string, body?: object) => {
    if (!baseUrl) return;
    setNotice(null);
    try {
      await apiFetch(baseUrl, path, {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      });
      await loadDevices();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleDump = async (target: string) => {
    if (!baseUrl) return;
    try {
      const res = await apiFetch<{ port: number; image_url: string; xml_path: string }>(
        baseUrl,
        `/api/devices/${target}/dump`,
        { method: "POST" }
      );
      setDumpPreview(res);
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleInstallAllApk = async () => {
    if (!baseUrl) return;
    try {
      await apiFetch(baseUrl, "/api/devices/install-apk", {
        method: "POST",
        body: JSON.stringify({ all_accounts: true, threads: 2 }),
      });
      setNotice("Started batch APK installation.");
      onRunStarted();
    } catch (e) {
      setNotice(String(e));
    }
  };

  const handleCreateDevice = async () => {
    if (!baseUrl || !createUid.trim()) return;
    try {
      await apiFetch(baseUrl, "/api/devices/create", {
        method: "POST",
        body: JSON.stringify({ uid: createUid.trim(), install_apk: true, use_proxy: true }),
      });
      setCreateOpen(false);
      setCreateUid("");
      loadDevices();
    } catch (e) {
      setNotice(String(e));
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => callDeviceAction("/api/devices/all/stop")}
            className="flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-1.5 text-xs text-rose-300 hover:bg-rose-900/40"
          >
            <Square size={13} />
            Stop All
          </button>
          <button
            onClick={() =>
              devices[0] &&
              callDeviceAction(`/api/devices/${devices[0].adb_port}/scrcpy`, {
                action: "tile_all",
              })
            }
            disabled={devices.length === 0}
            className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40"
          >
            <LayoutGrid size={13} />
            Tile Scrcpy Grid
          </button>
          <button
            onClick={handleInstallAllApk}
            className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
          >
            <Package size={13} />
            Batch Install APK
          </button>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => setCreateOpen(true)}
            className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500"
          >
            <Plus size={14} />
            Create Container
          </button>
          <button
            onClick={loadDevices}
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:bg-slate-800"
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
          </button>
        </div>
      </div>

      {notice && (
        <div className="rounded-lg border border-blue-500/30 bg-blue-950/30 px-3 py-2 text-xs text-blue-300">
          {notice}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {devices.map((dev) => {
          const running = dev.live_status === "running";
          return (
            <div
              key={dev.container_name}
              className="flex flex-col justify-between rounded-xl border border-slate-800 bg-slate-900/70 p-4"
            >
              <div>
                <div className="flex items-center justify-between">
                  <span className="font-mono text-xs font-semibold text-white">
                    Port {dev.adb_port}
                  </span>
                  <span
                    className={`rounded px-2 py-0.5 text-[10px] font-medium ${
                      running
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {dev.live_status}
                  </span>
                </div>
                <div className="mt-1 truncate text-xs text-slate-300">
                  UID: {dev.account_uid || "Unassigned"}
                </div>
                <div className="truncate text-[11px] text-slate-500">
                  {dev.container_name}
                </div>
              </div>

              <div className="mt-4 grid grid-cols-3 gap-1.5 text-[11px]">
                {running ? (
                  <button
                    onClick={() => callDeviceAction(`/api/devices/${dev.container_name}/stop`)}
                    className="flex items-center justify-center gap-1 rounded bg-rose-600/20 py-1.5 text-rose-300 hover:bg-rose-600/30"
                  >
                    <Square size={12} /> Stop
                  </button>
                ) : (
                  <button
                    onClick={() =>
                      callDeviceAction(`/api/devices/${dev.container_name}/start`, {
                        use_proxy: true,
                      })
                    }
                    className="flex items-center justify-center gap-1 rounded bg-emerald-600/20 py-1.5 text-emerald-300 hover:bg-emerald-600/30"
                  >
                    <Play size={12} /> Start
                  </button>
                )}

                {dev.scrcpy_open ? (
                  <button
                    onClick={() =>
                      callDeviceAction(`/api/devices/${dev.adb_port}/scrcpy`, {
                        action: "close",
                      })
                    }
                    className="flex items-center justify-center gap-1 rounded bg-amber-600/20 py-1.5 text-amber-300 hover:bg-amber-600/30"
                  >
                    <MonitorOff size={12} /> Close
                  </button>
                ) : (
                  <button
                    onClick={() =>
                      callDeviceAction(`/api/devices/${dev.adb_port}/scrcpy`, {
                        action: "open",
                        open_fb: true,
                      })
                    }
                    className="flex items-center justify-center gap-1 rounded bg-blue-600/20 py-1.5 text-blue-300 hover:bg-blue-600/30"
                  >
                    <Monitor size={12} /> Scrcpy
                  </button>
                )}

                <button
                  onClick={() => handleDump(dev.container_name)}
                  className="flex items-center justify-center gap-1 rounded bg-slate-800 py-1.5 text-slate-200 hover:bg-slate-700"
                >
                  <Camera size={12} /> Dump
                </button>

                <button
                  onClick={() =>
                    callDeviceAction(`/api/devices/${dev.adb_port}/scrcpy`, {
                      action: "hide_keyboard",
                    })
                  }
                  className="col-span-1 flex items-center justify-center gap-1 rounded bg-slate-800 py-1.5 text-slate-300 hover:bg-slate-700"
                  title="Hide virtual keyboard"
                >
                  <KeyboardOff size={12} /> Hide KB
                </button>

                <button
                  onClick={() => setPasteTarget(dev.adb_port)}
                  className="col-span-2 flex items-center justify-center gap-1 rounded bg-slate-800 py-1.5 text-slate-300 hover:bg-slate-700"
                >
                  <ClipboardPaste size={12} /> Paste Text
                </button>
              </div>
            </div>
          );
        })}
        {devices.length === 0 && (
          <div className="col-span-full rounded-xl border border-dashed border-slate-800 p-8 text-center text-xs text-slate-500">
            No Redroid containers in DB yet.
          </div>
        )}
      </div>

      <Modal
        open={Boolean(dumpPreview)}
        title={`Screen Dump Port ${dumpPreview?.port ?? ""}`}
        onClose={() => setDumpPreview(null)}
        maxWidth="max-w-md"
      >
        {dumpPreview && baseUrl && (
          <div className="space-y-2 text-xs">
            <img
              src={`${baseUrl}${dumpPreview.image_url}`}
              alt="Device Dump"
              className="mx-auto max-h-[60vh] rounded-lg border border-slate-800"
            />
            <div className="truncate font-mono text-[11px] text-slate-400">
              XML: {dumpPreview.xml_path}
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={pasteTarget !== null}
        title={`Paste Text to Port ${pasteTarget ?? ""}`}
        onClose={() => setPasteTarget(null)}
      >
        <div className="space-y-3 text-xs">
          <textarea
            rows={4}
            value={pasteText}
            onChange={(e) => setPasteText(e.target.value)}
            placeholder="Enter text to paste into device..."
            className="w-full rounded border border-slate-700 bg-slate-950 p-2.5 text-slate-100"
          />
          <div className="flex justify-end gap-2">
            <button
              onClick={() => setPasteTarget(null)}
              className="rounded border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              onClick={async () => {
                if (pasteTarget !== null) {
                  await callDeviceAction(`/api/devices/${pasteTarget}/scrcpy`, {
                    action: "paste_text",
                    text: pasteText,
                  });
                }
                setPasteTarget(null);
                setPasteText("");
              }}
              className="rounded bg-blue-600 px-3 py-1.5 font-medium text-white"
            >
              Send & Paste
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={createOpen}
        title="Create New Redroid Container"
        onClose={() => setCreateOpen(false)}
      >
        <div className="space-y-3 text-xs">
          <input
            value={createUid}
            onChange={(e) => setCreateUid(e.target.value)}
            placeholder="Facebook UID"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
          />
          <div className="flex justify-end gap-2">
            <button
              onClick={() => setCreateOpen(false)}
              className="rounded border border-slate-700 px-3 py-1.5 text-slate-300"
            >
              Cancel
            </button>
            <button
              onClick={handleCreateDevice}
              className="rounded bg-blue-600 px-3 py-1.5 font-medium text-white"
            >
              Create & Install APK
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}

import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export interface SidecarConfig {
  host: string;
  port: number;
  base_url: string;
  python_path: string | null;
  base_dir: string;
  status: "starting" | "online" | "reconnecting" | "python_missing" | "error";
  error: string | null;
}

export interface ToolCheckResult {
  name: string;
  available: boolean;
  version: string | null;
  detail: string | null;
}

export interface HostEnvironmentReport {
  os: string;
  tools: ToolCheckResult[];
  docker_daemon_running: boolean;
}

export function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function getSidecarConfig(): Promise<SidecarConfig> {
  if (!isTauriRuntime()) {
    return {
      host: "127.0.0.1",
      port: 8765,
      base_url: "http://127.0.0.1:8765",
      python_path: null,
      base_dir: ".",
      status: "online",
      error: null,
    };
  }
  return invoke<SidecarConfig>("get_sidecar_config");
}

export async function setPythonPath(path: string): Promise<SidecarConfig> {
  return invoke<SidecarConfig>("set_python_path", { path });
}

export async function restartSidecar(): Promise<SidecarConfig> {
  return invoke<SidecarConfig>("restart_sidecar");
}

export async function checkHostEnvironment(): Promise<HostEnvironmentReport> {
  return invoke<HostEnvironmentReport>("check_host_environment");
}

export async function openInFileManager(path: string): Promise<void> {
  return invoke<void>("open_in_file_manager", { path });
}

export async function listenSidecarStatus(
  cb: (cfg: SidecarConfig) => void
): Promise<UnlistenFn> {
  if (!isTauriRuntime()) {
    return () => {};
  }
  return listen<SidecarConfig>("sidecar-status", (event) => cb(event.payload));
}

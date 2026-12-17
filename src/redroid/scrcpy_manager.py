"""Scrcpy Process Supervisor for Redroid Containers - High Performance Version."""

import os
import re
import sys
import json
import time
import signal
import logging
import subprocess
from datetime import datetime
from typing import Dict, List, Optional, Any, Set
from pathlib import Path
from rich.console import Console
from rich.table import Table

from src.core.constants import get_adb_target
from src.db.repository import RedroidRepository
from src.redroid.manager import RedroidManager
from src.redroid.window_layout import WindowBounds, calculate_scrcpy_layout, reposition_scrcpy_window

logger = logging.getLogger(__name__)
console = Console()


class ScrcpyManager:
    """Manages scrcpy GUI process windows bound to Redroid containers."""

    def __init__(self):
        self.docker_mgr = RedroidManager()
        self._keyboard_hidden_targets: Set[str] = set()
        self._active_window_bounds: Dict[int, WindowBounds] = {}
        self._active_processes: Dict[int, subprocess.Popen] = {}

    def hide_virtual_keyboard(self, target: Any) -> bool:
        """Disables virtual on-screen soft keyboard for target container/port."""
        target_str = str(target)
        if target_str in self._keyboard_hidden_targets:
            return True
        ok = self.docker_mgr.hide_virtual_keyboard(target_str)
        if ok:
            self._keyboard_hidden_targets.add(target_str)
        return ok

    def show_virtual_keyboard(self, target: Any) -> bool:
        """Re-enables virtual on-screen soft keyboard for target container/port."""
        target_str = str(target)
        ok = self.docker_mgr.show_virtual_keyboard(target_str)
        if ok and target_str in self._keyboard_hidden_targets:
            self._keyboard_hidden_targets.discard(target_str)
        return ok

    def get_running_scrcpy_pids(self) -> Dict[int, List[int]]:
        """Returns a mapping of {adb_port: [pid_1, pid_2, ...]} for active scrcpy processes."""
        port_to_pids: Dict[int, List[int]] = {}

        if sys.platform == "win32":
            # Include tracked active Popen instances first
            for port, proc in list(self._active_processes.items()):
                if proc.poll() is None and proc.pid:
                    port_to_pids.setdefault(port, []).append(proc.pid)

            try:
                no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                ps_cmd = (
                    "Get-CimInstance Win32_Process -Filter \"Name='scrcpy.exe'\" "
                    "| Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
                )
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    creationflags=no_window,
                )
                raw = res.stdout.strip()
                if res.returncode == 0 and raw:
                    items = json.loads(raw)
                    if isinstance(items, dict):
                        items = [items]
                    for item in items:
                        pid = item.get("ProcessId")
                        cmdline = item.get("CommandLine") or ""
                        m = re.search(r"(?:\d{1,3}(?:\.\d{1,3}){3}|localhost):(\d+)", cmdline)
                        if pid and m:
                            port = int(m.group(1))
                            pids = port_to_pids.setdefault(port, [])
                            if int(pid) not in pids:
                                pids.append(int(pid))
            except Exception as e:
                logger.error(f"Error checking running scrcpy processes on Windows: {e}")
            return port_to_pids

        try:
            res = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=2)
            for line in res.stdout.splitlines():
                if "scrcpy" in line and "defunct" not in line and "grep" not in line:
                    parts = line.strip().split(None, 1)
                    if len(parts) >= 2 and parts[0].isdigit():
                        pid = int(parts[0])
                        cmdline = parts[1]
                        m = re.search(r"(?:\d{1,3}(?:\.\d{1,3}){3}|localhost):(\d+)", cmdline)
                        if m:
                            port = int(m.group(1))
                            port_to_pids.setdefault(port, []).append(pid)
        except Exception as e:
            logger.error(f"Error checking running scrcpy processes: {e}")
        return port_to_pids

    def open_scrcpy_process(
        self,
        adb_port: int,
        window_title: Optional[str] = None,
        bounds: Optional[WindowBounds] = None,
        force_reopen: bool = False
    ) -> Optional[subprocess.Popen]:
        """Launches a scrcpy process for a given ADB port and returns the subprocess.Popen instance."""
        pids = self.get_running_scrcpy_pids().get(adb_port, [])
        if pids and not force_reopen:
            logger.debug(f"scrcpy already running for port {adb_port} (PID: {pids}).")
            return self._active_processes.get(adb_port)

        if force_reopen and pids:
            self.close_scrcpy(adb_port)

        # Ensure virtual keyboard is hidden when launching scrcpy
        self.hide_virtual_keyboard(adb_port)

        adb_target = get_adb_target(adb_port)
        # Connect ADB target with short timeout
        try:
            subprocess.run(["adb", "connect", adb_target], capture_output=True, timeout=2)
        except Exception:
            return None

        # Fast check if adb is ready
        try:
            state_res = subprocess.run(
                ["adb", "-s", adb_target, "get-state"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if "device" not in state_res.stdout:
                logger.debug(f"ADB device {adb_target} not ready (state='{state_res.stdout.strip()}'). Skipping scrcpy launch.")
                return None
        except Exception:
            return None

        # Compute default bounds if not provided
        if bounds is None:
            active_p = [adb_port]
            for p in self.get_running_scrcpy_pids().keys():
                if p not in active_p:
                    active_p.append(p)
            layout = calculate_scrcpy_layout(active_p)
            bounds = layout.get(adb_port)

        title = window_title or f"Redroid Container (Port {adb_port})"
        cmd = [
            "scrcpy",
            "-s",
            adb_target,
            "--window-title",
            title,
            "--no-audio",
            "--no-mouse-hover",
            "--max-size",
            "720",
            "--max-fps",
            "30",
            "--video-bit-rate",
            "2M",
            "--shortcut-mod=lctrl,rctrl,lalt,lsuper",
            "--prefer-text",
            "--keyboard=sdk",
            "--mouse=sdk",
            "--mouse-bind=bhsn",
        ]

        if bounds:
            cmd.extend([
                f"--window-x={bounds.x}",
                f"--window-y={bounds.y}",
                f"--window-width={bounds.width}",
                f"--window-height={bounds.height}",
            ])

        env = os.environ.copy()
        if sys.platform.startswith("linux"):
            # Prefer X11/XWayland when DISPLAY is available: SDL2 Wayland can stick modifiers/multi-touch
            # and breaks wmctrl window positioning in window_layout.py.
            if "SDL_VIDEODRIVER" not in env:
                if env.get("DISPLAY"):
                    env["SDL_VIDEODRIVER"] = "x11"
                elif env.get("WAYLAND_DISPLAY"):
                    env["SDL_VIDEODRIVER"] = "wayland"
            elif "DISPLAY" not in env or not env["DISPLAY"]:
                env["DISPLAY"] = ":0"

        try:
            logger.info(f"Opening scrcpy window for {adb_target} ('{title}') at {bounds}...")
            logs_dir = Path("data/logs/scrcpy")
            logs_dir.mkdir(parents=True, exist_ok=True)
            log_file = logs_dir / f"scrcpy_{adb_port}.log"
            log_handle = open(log_file, "a")

            popen_kwargs: Dict[str, Any] = {
                "env": env,
                "stdout": log_handle,
                "stderr": log_handle,
            }
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True

            # Launch detached GUI process
            proc = subprocess.Popen(cmd, **popen_kwargs)
            # Close handle in parent process to avoid file descriptor leakage (child process holds its own dup)
            log_handle.close()
            self._active_processes[adb_port] = proc
            if bounds:
                self._active_window_bounds[adb_port] = bounds
            return proc
        except Exception as e:
            logger.error(f"Failed to open scrcpy for port {adb_port}: {e}")
            return None

    def open_scrcpy(
        self,
        adb_port: int,
        window_title: Optional[str] = None,
        bounds: Optional[WindowBounds] = None,
        force_reopen: bool = False
    ) -> bool:
        """Launches a scrcpy window for a given ADB port if not already open (or if force_reopen is True)."""
        proc = self.open_scrcpy_process(
            adb_port=adb_port,
            window_title=window_title,
            bounds=bounds,
            force_reopen=force_reopen,
        )
        if proc is not None:
            return True
        return not force_reopen and bool(self.get_running_scrcpy_pids().get(adb_port))

    def wait_for_scrcpy_close(
        self,
        adb_port: int,
        proc: Optional[subprocess.Popen] = None,
        poll_interval: float = 0.5
    ) -> None:
        """Blocks until the scrcpy window for adb_port is closed by user or process terminates."""
        time.sleep(1.0)
        target_proc = proc or self._active_processes.get(adb_port)

        # Mode A: Monitor direct Popen instance
        if target_proc is not None:
            try:
                while target_proc.poll() is None:
                    time.sleep(poll_interval)
            except KeyboardInterrupt:
                logger.info(f"Interrupted while waiting for scrcpy window on port {adb_port}. Closing scrcpy...")
                self.close_scrcpy(adb_port)
                raise
            finally:
                self._active_processes.pop(adb_port, None)
                self._active_window_bounds.pop(adb_port, None)
            return

        # Mode B: Monitor system PIDs
        try:
            while True:
                pids = self.get_running_scrcpy_pids().get(adb_port, [])
                if not pids:
                    break
                time.sleep(poll_interval)
        except KeyboardInterrupt:
            logger.info(f"Interrupted while waiting for scrcpy on port {adb_port}. Closing scrcpy...")
            self.close_scrcpy(adb_port)
            raise
        finally:
            self._active_processes.pop(adb_port, None)
            self._active_window_bounds.pop(adb_port, None)

    def get_host_clipboard(self) -> Optional[str]:
        """Reads host clipboard using pbpaste (macOS), PowerShell (Windows), or xclip (Linux)."""
        if sys.platform == "win32":
            try:
                no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    creationflags=no_window,
                )
                if res.returncode == 0 and res.stdout:
                    return res.stdout.rstrip("\r\n")
            except Exception:
                pass
            return None

        if sys.platform == "darwin":
            try:
                res = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=1)
                if res.returncode == 0 and res.stdout:
                    return res.stdout
            except Exception:
                pass

        for sel in ["clipboard", "primary"]:
            for target in [None, "UTF8_STRING", "STRING", "TEXT"]:
                cmd = ["xclip", "-selection", sel]
                if target:
                    cmd.extend(["-t", target])
                cmd.append("-o")
                try:
                    res = subprocess.run(cmd, capture_output=True, text=True, timeout=1)
                    if res.returncode == 0 and res.stdout:
                        return res.stdout
                except Exception:
                    pass
        return None

    def paste_to_device(self, adb_port: int, text: Optional[str] = None) -> bool:
        """Copies text (or host clipboard) directly into the Android device clipboard and triggers paste."""
        if not text:
            text = self.get_host_clipboard()

        if not text:
            logger.warning("No text provided and host clipboard is empty.")
            return False

        try:
            import uiautomator2 as u2
            adb_target = get_adb_target(adb_port)
            d = u2.connect(adb_target)
            d.set_clipboard(text)
            subprocess.run(["adb", "-s", adb_target, "shell", "input", "keyevent", "279"], capture_output=True, timeout=2)
            logger.info(f"Successfully pasted text into Redroid (Port {adb_port}): {text[:50]}...")
            return True
        except Exception as e:
            logger.error(f"Failed to paste text into Redroid {adb_port}: {e}")
            return False

    def close_scrcpy(self, adb_port: int) -> int:
        """Terminates all scrcpy windows associated with a given ADB port."""
        proc = self._active_processes.pop(adb_port, None)
        if proc:
            try:
                proc.terminate()
            except Exception:
                pass
        pids = self.get_running_scrcpy_pids().get(adb_port, [])
        killed = 0
        for pid in pids:
            try:
                logger.info(f"Closing scrcpy process PID {pid} for port {adb_port}...")
                if sys.platform == "win32":
                    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        capture_output=True,
                        timeout=3,
                        creationflags=no_window,
                    )
                else:
                    os.kill(pid, signal.SIGTERM)
                killed += 1
            except ProcessLookupError:
                pass
            except Exception as e:
                logger.warning(f"Failed to terminate scrcpy PID {pid}: {e}")
        self._active_window_bounds.pop(adb_port, None)
        return killed

    def sync_auto_scrcpy(
        self,
        running_containers: Optional[Set[str]] = None,
        scrcpy_pids: Optional[Dict[int, List[int]]] = None
    ) -> Dict[str, Any]:
        """Auto opens scrcpy for running containers and auto closes scrcpy for stopped containers in O(1) in-memory checks."""
        instances = RedroidRepository.list_all()

        if running_containers is None:
            running_containers = self.docker_mgr.get_running_container_names()

        if scrcpy_pids is None:
            scrcpy_pids = self.get_running_scrcpy_pids()

        opened = 0
        closed = 0
        rearranged = 0

        # 1. Determine active running ports
        active_instances = [inst for inst in instances if inst.container_name in running_containers]
        active_ports = [inst.adb_port for inst in active_instances]

        # 2. Compute dynamic layout for all active ports
        target_layouts = calculate_scrcpy_layout(active_ports)

        # 3. Synchronize each registered instance
        for inst in instances:
            try:
                is_running = inst.container_name in running_containers
                port = inst.adb_port

                if is_running:
                    # Automatically hide virtual keyboard for scrcpy session
                    if inst.container_name not in self._keyboard_hidden_targets:
                        self.hide_virtual_keyboard(inst.container_name)
                        self._keyboard_hidden_targets.add(inst.container_name)

                    target_bounds = target_layouts.get(port)
                    title = f"Redroid [UID: {inst.account_uid or 'Unknown'}] (Port: {port})"

                    # Case A: Container running, scrcpy NOT open -> open with computed bounds
                    if port not in scrcpy_pids:
                        if self.open_scrcpy(port, window_title=title, bounds=target_bounds):
                            opened += 1
                    # Case B: Container running, scrcpy ALREADY open -> check if bounds changed
                    else:
                        current_bounds = self._active_window_bounds.get(port)
                        if target_bounds and current_bounds != target_bounds:
                            # Attempt OS-level repositioning
                            moved = reposition_scrcpy_window(port, target_bounds)
                            if not moved:
                                # Fallback: smoothly reopen with new geometry
                                self.open_scrcpy(port, window_title=title, bounds=target_bounds, force_reopen=True)
                            self._active_window_bounds[port] = target_bounds
                            rearranged += 1
                else:
                    self._keyboard_hidden_targets.discard(inst.container_name)
                    # Container is not running, close scrcpy if open
                    if port in scrcpy_pids:
                        closed += self.close_scrcpy(port)
            except Exception as e:
                logger.warning(f"Error syncing container {inst.container_name}: {e}")

        # 4. Also close any orphaned scrcpy processes for ports not in registered running instances
        active_ports_set = set(active_ports)
        for port, pids in list(scrcpy_pids.items()):
            if port not in active_ports_set:
                closed += self.close_scrcpy(port)

        return {
            "opened": opened,
            "closed": closed,
            "rearranged": rearranged,
            "running_containers": len(active_ports),
            "layout": target_layouts
        }

    def watch_loop(self, interval_seconds: float = 1.0):
        """Continuously monitors Redroid processes and auto toggles scrcpy windows in real-time with instant in-memory rendering."""
        from rich.live import Live

        def generate_dashboard(
            running_containers: Set[str],
            scrcpy_pids: Dict[int, List[int]],
            instances: list
        ) -> Table:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            running_containers_count = sum(1 for inst in instances if inst.container_name in running_containers)
            open_scrcpy_count = sum(1 for inst in instances if inst.adb_port in scrcpy_pids)

            table = Table(
                title=f"🖥  [bold cyan]Redroid Container & Scrcpy Live Supervisor[/bold cyan] (Real-time) — [yellow]{now_str}[/yellow]\n"
                      f"[dim]Running Containers: [green]{running_containers_count}[/green] | Open Scrcpy Windows: [green]{open_scrcpy_count}[/green] | Press [red]Ctrl+C[/red] to exit[/dim]",
                expand=True,
                show_lines=True,
            )
            table.add_column("Container ID", style="cyan", width=14)
            table.add_column("Container Name", style="magenta", width=28)
            table.add_column("ADB Port", style="yellow", justify="center", width=10)
            table.add_column("FB UID", style="green", width=18)
            table.add_column("Container Status", style="bold", justify="center", width=18)
            table.add_column("Scrcpy GUI Status", style="bold", width=30)

            for inst in instances:
                live_status = "running" if inst.container_name in running_containers else "stopped"
                pids = scrcpy_pids.get(inst.adb_port, [])

                if live_status == "running":
                    c_status = "[bold green]● RUNNING[/bold green]"
                else:
                    c_status = "[dim yellow]■ STOPPED[/dim yellow]"

                if pids:
                    pid_str = ", ".join(map(str, pids))
                    bounds = self._active_window_bounds.get(inst.adb_port)
                    if bounds:
                        s_status = f"[bold bright_green]▶ OPEN ({bounds.width}x{bounds.height} @ {bounds.x},{bounds.y})[/bold bright_green]"
                    else:
                        s_status = f"[bold bright_green]▶ OPEN (PID: {pid_str})[/bold bright_green]"
                else:
                    if live_status == "running":
                        s_status = "[bold yellow]⏳ CONNECTING...[/bold yellow]"
                    else:
                        s_status = "[dim white]⏹ CLOSED[/dim white]"

                table.add_row(
                    inst.container_id[:12] if inst.container_id else "-",
                    inst.container_name,
                    str(inst.adb_port),
                    inst.account_uid or "-",
                    c_status,
                    s_status,
                )
            return table

        console.print("[bold cyan]🚀 Starting Scrcpy Supervisor (Ultra-Fast Real-Time Monitor)...[/bold cyan]")
        console.print("[dim]Monitoring Redroid containers... Press Ctrl+C to exit.[/dim]\n")

        # Initial fast snapshot
        init_instances = RedroidRepository.list_all()
        init_running = self.docker_mgr.get_running_container_names()
        init_pids = self.get_running_scrcpy_pids()

        try:
            with Live(generate_dashboard(init_running, init_pids, init_instances), refresh_per_second=2) as live:
                while True:
                    # 1. Fetch live system states in only 2 fast calls total
                    instances = RedroidRepository.list_all()
                    running_containers = self.docker_mgr.get_running_container_names()
                    scrcpy_pids = self.get_running_scrcpy_pids()

                    # 2. Sync scrcpy processes
                    try:
                        self.sync_auto_scrcpy(running_containers=running_containers, scrcpy_pids=scrcpy_pids)
                    except Exception as e:
                        logger.warning(f"Supervisor sync cycle encountered an error: {e}")

                    # 3. Update dashboard in-memory (0ms lag)
                    live.update(generate_dashboard(running_containers, scrcpy_pids, instances))
                    time.sleep(interval_seconds)
        except KeyboardInterrupt:
            console.print("\n[yellow]Scrcpy Supervisor stopped.[/yellow]")

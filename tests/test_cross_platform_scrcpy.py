"""Unit tests for cross-platform ScrcpyManager, window_layout, and constants."""

import subprocess
from unittest.mock import MagicMock, patch

from src.core.constants import get_adb_host, get_adb_target
from src.redroid.scrcpy_manager import ScrcpyManager
from src.redroid.window_layout import WindowBounds, get_screen_resolution, reposition_scrcpy_window


def test_get_adb_host_and_target(monkeypatch):
    monkeypatch.setenv("REDROID_ADB_HOST", "192.168.1.50")
    assert get_adb_host() == "192.168.1.50"
    assert get_adb_target(5555) == "192.168.1.50:5555"


def test_scrcpy_pids_windows_powershell(monkeypatch):
    mgr = ScrcpyManager()
    monkeypatch.setattr("src.redroid.scrcpy_manager.sys.platform", "win32")

    fake_res = MagicMock(
        returncode=0,
        stdout='[{"ProcessId": 1234, "CommandLine": "scrcpy.exe -s 127.0.0.1:5555"}, {"ProcessId": 5678, "CommandLine": "scrcpy.exe -s 192.168.1.10:5565"}]',
    )
    with patch("src.redroid.scrcpy_manager.subprocess.run", return_value=fake_res):
        pids = mgr.get_running_scrcpy_pids()

    assert pids[5555] == [1234]
    assert pids[5565] == [5678]


def test_scrcpy_open_uses_start_new_session_on_posix(monkeypatch, tmp_path):
    mgr = ScrcpyManager()
    mgr.hide_virtual_keyboard = MagicMock(return_value=True)
    mgr.get_running_scrcpy_pids = MagicMock(return_value={})
    monkeypatch.setattr("src.redroid.scrcpy_manager.sys.platform", "linux")
    monkeypatch.chdir(tmp_path)

    adb_ok = MagicMock(returncode=0, stdout="device\n", stderr="")
    fake_proc = MagicMock(pid=9999)

    with patch("src.redroid.scrcpy_manager.subprocess.run", return_value=adb_ok), patch(
        "src.redroid.scrcpy_manager.subprocess.Popen", return_value=fake_proc
    ) as popen_mock:
        proc = mgr.open_scrcpy_process(5555, bounds=WindowBounds(0, 0, 400, 800))

    assert proc is fake_proc
    kwargs = popen_mock.call_args.kwargs
    assert kwargs.get("start_new_session") is True
    assert "preexec_fn" not in kwargs


def test_scrcpy_open_uses_creationflags_on_windows(monkeypatch, tmp_path):
    mgr = ScrcpyManager()
    mgr.hide_virtual_keyboard = MagicMock(return_value=True)
    mgr.get_running_scrcpy_pids = MagicMock(return_value={})
    monkeypatch.setattr("src.redroid.scrcpy_manager.sys.platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.chdir(tmp_path)

    adb_ok = MagicMock(returncode=0, stdout="device\n", stderr="")
    fake_proc = MagicMock(pid=4321)

    with patch("src.redroid.scrcpy_manager.subprocess.run", return_value=adb_ok), patch(
        "src.redroid.scrcpy_manager.subprocess.Popen", return_value=fake_proc
    ) as popen_mock:
        proc = mgr.open_scrcpy_process(5555, bounds=WindowBounds(0, 0, 400, 800))

    assert proc is fake_proc
    kwargs = popen_mock.call_args.kwargs
    assert kwargs.get("creationflags") == (0x200 | 0x08000000)
    assert "preexec_fn" not in kwargs


def test_scrcpy_close_uses_taskkill_on_windows(monkeypatch):
    mgr = ScrcpyManager()
    monkeypatch.setattr("src.redroid.scrcpy_manager.sys.platform", "win32")
    mgr.get_running_scrcpy_pids = MagicMock(return_value={5555: [7777]})

    with patch("src.redroid.scrcpy_manager.subprocess.run") as run_mock:
        killed = mgr.close_scrcpy(5555)

    assert killed == 1
    assert run_mock.call_args.args[0][:3] == ["taskkill", "/PID", "7777"]


def test_windows_clipboard_uses_powershell(monkeypatch):
    mgr = ScrcpyManager()
    monkeypatch.setattr("src.redroid.scrcpy_manager.sys.platform", "win32")
    fake_res = MagicMock(returncode=0, stdout="hello-clip\r\n")

    with patch("src.redroid.scrcpy_manager.subprocess.run", return_value=fake_res):
        assert mgr.get_host_clipboard() == "hello-clip"


def test_windows_screen_resolution_and_reposition(monkeypatch):
    monkeypatch.setattr("src.redroid.window_layout.sys.platform", "win32")

    fake_user32 = MagicMock()
    fake_user32.GetSystemMetrics.side_effect = [2560, 1440]

    with patch.dict("sys.modules", {"ctypes": MagicMock(windll=MagicMock(user32=fake_user32))}):
        w, h = get_screen_resolution()

    assert (w, h) == (2560, 1440)
    # Also verify reposition_scrcpy_window gracefully returns bool on win32 mock
    assert isinstance(reposition_scrcpy_window(5555, WindowBounds(0, 0, 500, 800)), bool)

#!/usr/bin/env python3
"""
Khởi động Redroid Container và Scrcpy theo nhóm tài khoản (Daily Rotation Groups).

Quy trình hoạt động:
1. Phân bổ tài khoản thành 7 nhóm cố định tương ứng 7 ngày trong tuần (Thứ 2 -> Chủ Nhật).
2. Xác định nhóm cần chạy (mặc định: nhóm của ngày hôm nay, hoặc chỉ định qua --day).
3. Concurrency được tính toán tự động dựa trên số lượng proxy có status = 'available' trong DB.
4. Mỗi worker:
   - Thuê (acquire) 1 proxy available.
   - Khởi động Redroid container gắn với proxy đó.
   - Tự động mở cửa sổ Scrcpy (và ứng dụng Facebook).
   - Chờ người dùng đóng cửa sổ Scrcpy.
   - Khi Scrcpy đóng: Tự động dừng container, giải phóng proxy về 'available',
     và chuyển sang tài khoản tiếp theo trong hàng đợi.

Sử dụng:
  python scripts/run_group_scrcpy.py --dry-run
  python scripts/run_group_scrcpy.py --day 2
  python scripts/run_group_scrcpy.py --day today
  python scripts/run_group_scrcpy.py --group-id 0 --day 6
"""

import os
import sys
import time
import signal
import queue
import logging
import threading
from pathlib import Path
from typing import Optional, List, Dict, Any
from concurrent.futures import ThreadPoolExecutor

# Đưa thư mục gốc dự án vào sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import typer
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

from src.core.logger import setup_logging
from src.core.constants import MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.models import Account, Proxy, ProxyStatus
from src.db.database import init_db
from src.db.repository import (
    AccountRepository,
    ProxyRepository,
    RedroidRepository,
)
from src.automation.daily_rotation import (
    parse_target_weekday,
    partition_accounts_by_weekday,
    WEEKDAY_LABELS,
)
from src.redroid.manager import RedroidManager
from src.redroid.scrcpy_manager import ScrcpyManager
from src.redroid.proxy_configurator import ContainerProxyConfigurator
from src.automation.base_automator import BaseAutomator

setup_logging()
init_db()

logger = logging.getLogger(__name__)
console = Console()

app = typer.Typer(help="Khởi động Redroid container & Scrcpy theo nhóm với concurrency dựa trên Proxy available")

# Biến toàn cục quản lý dừng tiến trình khi nhận Ctrl+C
stop_event = threading.Event()
active_workers_lock = threading.Lock()
active_instances: Dict[str, Dict[str, Any]] = {}


def handle_sigint(sig, frame):
    console.print("\n[bold red]🛑 Nhận tín hiệu ngắt (Ctrl+C). Đang dừng các tác vụ và giải phóng tài nguyên...[/bold red]")
    stop_event.set()
    with active_workers_lock:
        for uid, info in list(active_instances.items()):
            try:
                scrcpy_mgr: ScrcpyManager = info.get("scrcpy_mgr")
                adb_port = info.get("adb_port")
                if scrcpy_mgr and adb_port:
                    scrcpy_mgr.close_scrcpy(adb_port)
            except Exception:
                pass
            try:
                redroid_mgr: RedroidManager = info.get("redroid_mgr")
                c_name = info.get("container_name")
                if redroid_mgr and c_name:
                    redroid_mgr.stop_instance(c_name)
            except Exception:
                pass
            try:
                proxy_id = info.get("proxy_id")
                if proxy_id:
                    ProxyRepository.release_proxy_by_id(proxy_id)
            except Exception:
                pass
    sys.exit(0)


signal.signal(signal.SIGINT, handle_sigint)


def get_available_proxies() -> List[Proxy]:
    """Lấy danh sách các proxy có status = 'available' và chưa bị gán."""
    all_proxies = ProxyRepository.list_all()
    available = []
    for p in all_proxies:
        st = p.status.value if hasattr(p.status, "value") else str(p.status)
        if st.lower() == "available" and (not p.assigned_account_uid):
            available.append(p)
    return available


def run_account_scrcpy_session(
    acc: Account,
    day_name: str,
    open_fb: bool = True,
    redroid_mgr: Optional[RedroidManager] = None,
    scrcpy_mgr: Optional[ScrcpyManager] = None,
) -> bool:
    """
    Vòng đời 1 phiên của tài khoản:
    1. Thuê proxy available từ DB
    2. Khởi động container Redroid và nạp proxy
    3. Mở Scrcpy và Facebook App
    4. Giữ cửa sổ Scrcpy chờ người dùng thao tác
    5. Khi Scrcpy đóng: Dừng container, giải phóng proxy
    """
    uid = acc.uid
    if not redroid_mgr:
        redroid_mgr = RedroidManager()
    if not scrcpy_mgr:
        scrcpy_mgr = ScrcpyManager()

    console.print(f"\n[bold cyan]━━━━━━━━━━━━━ [BẮT ĐẦU] UID: {uid} ({acc.username or 'No Name'}) ━━━━━━━━━━━━━[/bold cyan]")

    proxy: Optional[Proxy] = None
    redroid_inst = None
    proc = None

    try:
        if stop_event.is_set():
            return False

        # 1. Thuê proxy available
        console.print(f"[yellow]⏳ UID {uid}: Đang lấy proxy 'available' từ pool...[/yellow]")
        max_proxy_wait = 60
        wait_start = time.time()
        while time.time() - wait_start < max_proxy_wait:
            if stop_event.is_set():
                return False
            proxy = ProxyRepository.acquire_available_proxy(uid)
            if proxy:
                break
            time.sleep(2.0)

        if not proxy:
            console.print(f"[bold red]❌ UID {uid}: Không thể lấy proxy available sau {max_proxy_wait}s. Bỏ qua tài khoản này.[/bold red]")
            return False

        console.print(f"[green]✔ UID {uid}: Đã gán Proxy #{proxy.id} ({proxy.name or proxy.url[:40]}...)[/green]")

        # Đăng ký thông tin vào active_instances để giải phóng nếu dính Ctrl+C
        with active_workers_lock:
            active_instances[uid] = {
                "proxy_id": proxy.id,
                "redroid_mgr": redroid_mgr,
                "scrcpy_mgr": scrcpy_mgr,
            }

        if stop_event.is_set():
            return False

        # 2. Khởi tạo / Khởi động Redroid Container
        redroid_inst = RedroidRepository.get_by_account_uid(uid)
        if not redroid_inst:
            console.print(f"[cyan]📦 UID {uid}: Chưa có container. Đang tự động tạo mới Redroid container...[/cyan]")
            redroid_inst = redroid_mgr.create_instance(account_uid=uid, proxy_url=proxy.url, use_proxy=True)
            AccountRepository.bind_container(uid, redroid_inst.container_id, redroid_inst.device_profile_id or "")
        else:
            live_status = redroid_mgr.get_live_docker_status(redroid_inst.container_name)
            if live_status == "running":
                console.print(f"[cyan]📦 Container '{redroid_inst.container_name}' đang chạy. Đang áp dụng proxy...[/cyan]")
                ContainerProxyConfigurator.configure_proxy_for_container(redroid_inst.container_name, proxy.url)
            elif live_status == "stopped":
                console.print(f"[cyan]📦 Container '{redroid_inst.container_name}' đang dừng. Đang khởi động lại...[/cyan]")
                redroid_mgr.start_instance(redroid_inst.container_name, proxy_url=proxy.url, use_proxy=True)
            else:  # not_found
                console.print(f"[yellow]📦 Container '{redroid_inst.container_name}' không tồn tại trong Docker. Đang tạo mới...[/yellow]")
                redroid_inst = redroid_mgr.create_instance(account_uid=uid, proxy_url=proxy.url, use_proxy=True)
                AccountRepository.bind_container(uid, redroid_inst.container_id, redroid_inst.device_profile_id or "")

        with active_workers_lock:
            active_instances[uid]["container_name"] = redroid_inst.container_name
            active_instances[uid]["adb_port"] = redroid_inst.adb_port

        # 3. Kết nối ADB và mở Facebook App nếu được yêu cầu
        adb_port = redroid_inst.adb_port
        console.print(f"[green]✔ Container đã sẵn sàng tại ADB Port {adb_port}.[/green]")

        if open_fb and not stop_event.is_set():
            console.print(f"[dim cyan]🚀 Đang khởi chạy ứng dụng Facebook trên port {adb_port}...[/dim cyan]")
            try:
                automator = BaseAutomator(adb_port=adb_port)
                if automator.initialize():
                    automator.open_facebook_app(deeplink="fb://feed", max_attempts=3)
                    automator.close()
            except Exception as e:
                console.print(f"[dim yellow]Lưu ý khi mở Facebook: {e}[/dim yellow]")

        if stop_event.is_set():
            return False

        # 4. Mở cửa sổ Scrcpy
        title = f"Redroid [{uid}] {acc.username or ''} (Port {adb_port}) - {day_name}"
        console.print(f"[bold green]🖥️ Đang mở cửa sổ Scrcpy cho UID {uid} ('{title}')...[/bold green]")
        proc = scrcpy_mgr.open_scrcpy_process(adb_port, window_title=title, force_reopen=True)

        if not proc and not scrcpy_mgr.get_running_scrcpy_pids().get(adb_port):
            console.print(f"[bold red]❌ Không thể khởi chạy Scrcpy cho port {adb_port}![/bold red]")
            return False

        # 5. Chờ người dùng đóng cửa sổ Scrcpy
        console.print(
            f"[bold yellow]👉 Cửa sổ Scrcpy đang mở cho UID {uid}.\n"
            f"   (Hãy thao tác trên màn hình. Khi bạn ĐÓNG cửa sổ Scrcpy, "
            f"hệ thống sẽ tự giải phóng proxy & khởi động tài khoản tiếp theo!)[/bold yellow]"
        )
        scrcpy_mgr.wait_for_scrcpy_close(adb_port, proc=proc)
        console.print(f"[bold green]✔ Đã đóng cửa sổ Scrcpy của UID {uid}.[/bold green]")
        return True

    except Exception as e:
        console.print(f"[bold red]❌ Lỗi trong phiên làm việc của UID {uid}: {e}[/bold red]")
        logger.exception(f"Lỗi khi chạy scrcpy session UID {uid}")
        return False

    finally:
        # 6. Dọn dẹp tài nguyên: Dừng container & giải phóng proxy
        if redroid_inst:
            console.print(f"[yellow]⏹ Đang dừng container '{redroid_inst.container_name}' để giải phóng tài nguyên...[/yellow]")
            try:
                redroid_mgr.stop_instance(redroid_inst.container_name)
            except Exception as se:
                logger.warning(f"Lỗi khi dừng container: {se}")

        if proxy and proxy.id:
            console.print(f"[dim green]🔄 Đang giải phóng Proxy #{proxy.id} về trạng thái 'available'...[/dim green]")
            try:
                ProxyRepository.release_proxy_by_id(proxy.id)
            except Exception as pe:
                logger.warning(f"Lỗi khi giải phóng proxy: {pe}")

        with active_workers_lock:
            active_instances.pop(uid, None)


@app.command()
def main(
    day: Optional[str] = typer.Option(
        None,
        "--day",
        "-d",
        help="Thứ cần chạy (2, 3, 4, 5, 6, 7, cn hoặc 'today'). Mặc định: ngày hôm nay",
    ),
    group_id: int = typer.Option(
        0,
        "--group-id",
        "-g",
        help="Account group_id trong CSDL (mặc định: 0)",
    ),
    status: str = typer.Option(
        "live",
        "--status",
        "-s",
        help="Lọc trạng thái nick (live, idle, all. Mặc định: live)",
    ),
    max_concurrency: Optional[int] = typer.Option(
        None,
        "--max-concurrency",
        "-m",
        help="Giới hạn tối đa concurrency (nếu không đặt, sẽ bằng số lượng Proxy available)",
    ),
    open_app: bool = typer.Option(
        True,
        "--open-app/--no-app",
        help="Tự động mở Facebook app khi khởi động container (Mặc định: True)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Xem trước danh sách tài khoản theo nhóm và số lượng proxy khả dụng",
    ),
):
    """
    Khởi động Redroid container & Scrcpy theo nhóm với concurrency dựa trên Proxy available.
    """
    # 1. Xác định thứ và phân bổ tài khoản
    day_idx = parse_target_weekday(day)
    day_vi, day_en = WEEKDAY_LABELS.get(day_idx, ("Không xác định", "Unknown"))
    day_name = f"{day_vi} ({day_en})"

    console.print(f"[bold cyan]🔍 Đang phân bổ tài khoản nhóm (group_id = {group_id}, status = '{status}')...[/bold cyan]")
    buckets = partition_accounts_by_weekday(group_id=group_id, status_filter=status)
    group_accounts = buckets.get(day_idx, [])

    # 2. Kiểm tra proxy có status = 'available'
    available_proxies = get_available_proxies()
    avail_count = len(available_proxies)

    # 3. Tính toán concurrency
    if max_concurrency and max_concurrency > 0:
        concurrency = min(avail_count, max_concurrency)
    else:
        concurrency = avail_count

    # Giới hạn an toàn theo môi trường phần cứng nếu concurrency quá lớn
    if concurrency > MAX_CONCURRENT_REDROID_CONTAINERS:
        console.print(
            f"[yellow]⚠️ Số proxy available ({concurrency}) vượt mức container an toàn ({MAX_CONCURRENT_REDROID_CONTAINERS}). "
            f"Tự động điều chỉnh concurrency về {MAX_CONCURRENT_REDROID_CONTAINERS}.[/yellow]"
        )
        concurrency = MAX_CONCURRENT_REDROID_CONTAINERS

    # 4. Hiển thị bảng tóm tắt
    table = Table(title=f"📋 Kế Hoạch Chạy Nhóm: {day_name} (Group ID: {group_id})", show_lines=True)
    table.add_column("Chỉ Số", style="bold cyan")
    table.add_column("Giá Trị", style="white")

    table.add_row("Thứ chỉ định", f"[bold green]{day_name}[/bold green]")
    table.add_row("Tổng số tài khoản trong nhóm này", f"[bold yellow]{len(group_accounts)}[/bold yellow] nick")
    table.add_row("Số lượng Proxy Available", f"[bold green]{avail_count}[/bold green] proxy")
    table.add_row("Concurrency thực tế", f"[bold magenta]{concurrency}[/bold magenta] luồng song song")
    table.add_row("Tự động mở FB App", "Bật" if open_app else "Tắt")
    console.print(table)

    if dry_run:
        console.print("\n[bold yellow]🔍 [DRY RUN] Danh sách tài khoản thuộc nhóm:[/bold yellow]")
        acc_table = Table(show_lines=True)
        acc_table.add_column("STT", justify="center")
        acc_table.add_column("UID", style="cyan")
        acc_table.add_column("Tên Tài Khoản", style="white")
        acc_table.add_column("Trạng Thái", style="green")

        for idx, acc in enumerate(group_accounts, 1):
            acc_table.add_row(str(idx), acc.uid, acc.username or "N/A", str(acc.status))
        console.print(acc_table)

        console.print("\n[bold green]Danh sách Proxy Available hiện tại:[/bold green]")
        for p in available_proxies:
            console.print(f"  • ID #{p.id} | Name: {p.name or 'N/A'} | URL: {p.url[:45]}...")
        return

    if not group_accounts:
        console.print(f"[bold yellow]⚠️ Không có tài khoản nào thuộc nhóm {day_name} với status = '{status}'. Thoát.[/bold yellow]")
        return

    if concurrency <= 0:
        console.print(
            "[bold red]❌ Không có Proxy nào có status = 'available' trong CSDL!\n"
            "   Concurrency phụ thuộc vào proxy available nên không thể khởi động.\n"
            "   Gợi ý: Kiểm tra danh sách proxy: python main-cli.py proxy list\n"
            "          Hoặc reset proxy: python main-cli.py proxy set-status <id> available[/bold red]"
        )
        return

    # 5. Đưa danh sách tài khoản vào Queue và khởi chạy Worker Pool
    acc_queue: queue.Queue = queue.Queue()
    for acc in group_accounts:
        acc_queue.put(acc)

    redroid_mgr = RedroidManager()
    scrcpy_mgr = ScrcpyManager()

    total_tasks = len(group_accounts)
    console.print(
        f"\n[bold green]🚀 Bắt đầu xử lý {total_tasks} tài khoản của nhóm {day_name} "
        f"với Concurrency = {concurrency} (phụ thuộc {avail_count} proxy available)...[/bold green]\n"
    )

    def worker_loop(worker_id: int):
        while not stop_event.is_set():
            try:
                account: Account = acc_queue.get_nowait()
            except queue.Empty:
                break

            try:
                run_account_scrcpy_session(
                    acc=account,
                    day_name=day_name,
                    open_fb=open_app,
                    redroid_mgr=redroid_mgr,
                    scrcpy_mgr=scrcpy_mgr,
                )
            except Exception as e:
                console.print(f"[bold red]Worker #{worker_id} gặp lỗi khi xử lý UID {account.uid}: {e}[/bold red]")
            finally:
                acc_queue.task_done()

    threads: List[threading.Thread] = []
    for wid in range(1, concurrency + 1):
        t = threading.Thread(target=worker_loop, args=(wid,), daemon=True)
        t.start()
        threads.append(t)

    # Chờ tất cả worker hoàn thành hoặc nhận Ctrl+C
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        handle_sigint(None, None)

    console.print(f"\n[bold green]🎉 Hoàn tất tất cả tài khoản trong nhóm {day_name}![/bold green]")


if __name__ == "__main__":
    app()

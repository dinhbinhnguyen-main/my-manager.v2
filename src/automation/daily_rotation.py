"""Daily Account Rotation Automation (Account rotation schedule by day of the week).

Partitions accounts in the database (group_id = -1) into 7 fixed groups corresponding to the 7 days of the week:
- Monday group (index 0)
- Tuesday group (index 1)
- Wednesday group (index 2)
- Thursday group (index 3)
- Friday group (index 4)
- Saturday group (index 5)
- Sunday group (index 6)

Operational logic:
- On day X (or specified via --day):
  - Accounts assigned to day X run 'single_listing' (individual marketplace/group listing).
  - All accounts belonging to the remaining 6 groups run 'scroll_feed' (news feed warm-up and interaction).
"""

import logging
import re
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.core.constants import BASE_DIR, MAX_CONCURRENT_REDROID_CONTAINERS
from src.core.models import Account
from src.db.repository import AccountRepository, ProxyRepository, SettingRepository, recover_orphan_resources

logger = logging.getLogger(__name__)
console = Console()

WEEKDAY_LABELS = {
    0: "Monday",
    1: "Tuesday",
    2: "Wednesday",
    3: "Thursday",
    4: "Friday",
    5: "Saturday",
    6: "Sunday",
}


def parse_target_weekday(target_input: Optional[Any] = None) -> int:
    """
    Parses user input into standard Python weekday integer (0 = Monday ... 6 = Sunday).
    If target_input is None or empty, returns current local day of the week.
    """
    if target_input is None or str(target_input).strip() == "":
        return datetime.now().weekday()

    raw = str(target_input).strip().lower()
    raw_clean = re.sub(r'[\s_\-]', '', raw)

    mapping = {
        # Monday (0)
        "2": 0, "thu2": 0, "t2": 0, "mon": 0, "monday": 0,
        # Tuesday (1)
        "3": 1, "thu3": 1, "t3": 1, "tue": 1, "tuesday": 1,
        # Wednesday (2)
        "4": 2, "thu4": 2, "t4": 2, "wed": 2, "wednesday": 2,
        # Thursday (3)
        "5": 3, "thu5": 3, "t5": 3, "thu": 3, "thursday": 3,
        # Friday (4)
        "6": 4, "thu6": 4, "t6": 4, "fri": 4, "friday": 4,
        # Saturday (5)
        "7": 5, "thu7": 5, "t7": 5, "sat": 5, "saturday": 5,
        # Sunday (6)
        "8": 6, "cn": 6, "chunhat": 6, "chu_nhat": 6, "sun": 6, "sunday": 6,
    }

    if raw_clean in mapping:
        return mapping[raw_clean]

    try:
        val = int(raw)
        if 0 <= val <= 6:
            return val
    except ValueError:
        pass

    logger.warning(f"Could not parse weekday '{target_input}'. Falling back to current local day.")
    return datetime.now().weekday()


def compute_account_weekday(acc: Account, anchor_mode: Optional[str] = None) -> int:
    """
    Deterministically computes an account's permanent rotation weekday (0=Monday .. 6=Sunday)
    independent of other accounts' statuses so checkpoint/limited changes never shift the schedule.
    """
    mode = (anchor_mode or SettingRepository.get("rotation_anchor_mode", "explicit_column") or "explicit_column").strip().lower()
    if mode == "uid_modulo":
        uid_str = str(acc.uid or "").strip()
        if uid_str.isdigit():
            return int(uid_str) % 7
        return zlib.crc32(uid_str.encode("utf-8")) % 7

    if mode == "account_id":
        if acc.id is not None:
            return int(acc.id) % 7
        uid_str = str(acc.uid or "").strip()
        return int(uid_str) % 7 if uid_str.isdigit() else zlib.crc32(uid_str.encode("utf-8")) % 7

    # Default: "explicit_column" -> use acc.rotation_day if set, else fallback to id % 7
    if acc.rotation_day is not None:
        return int(acc.rotation_day) % 7
    if acc.id is not None:
        return int(acc.id) % 7
    uid_str = str(acc.uid or "").strip()
    return int(uid_str) % 7 if uid_str.isdigit() else zlib.crc32(uid_str.encode("utf-8")) % 7


def partition_accounts_by_weekday(
    group_id: int = 0,
    status_filter: Optional[str] = "live",
    anchor_mode: Optional[str] = None,
) -> Dict[int, List[Account]]:
    """
    Fetches all accounts in `group_id` and places each account into its fixed weekday bucket (0..6)
    BEFORE applying `status_filter`, guaranteeing status changes on one account never shift others.
    """
    all_accs = AccountRepository.list_by_group(group_id=group_id, limit=10000)
    all_accs.sort(key=lambda a: (a.id if a.id is not None else 0, a.uid))

    resolved_mode = anchor_mode or SettingRepository.get("rotation_anchor_mode", "explicit_column") or "explicit_column"
    want_status = status_filter.lower() if (status_filter and status_filter.lower() != "all") else None

    buckets: Dict[int, List[Account]] = {i: [] for i in range(7)}
    for acc in all_accs:
        weekday_idx = compute_account_weekday(acc, anchor_mode=resolved_mode)
        if want_status is not None:
            acc_status = (acc.status.value if hasattr(acc.status, "value") else str(acc.status)).lower()
            if acc_status != want_status:
                continue
        buckets[weekday_idx].append(acc)

    return buckets


def get_daily_rotation_plan(
    group_id: int = 0,
    target_day: Optional[Any] = None,
    status_filter: Optional[str] = "live",
) -> Dict[str, Any]:
    """
    Calculates the execution plan for today (or the target day):
    - target_day_idx: weekday index (0..6)
    - listing_accounts: accounts scheduled for 'single_listing'
    - feed_accounts: accounts scheduled for 'scroll_feed'
    """
    day_idx = parse_target_weekday(target_day)
    buckets = partition_accounts_by_weekday(group_id=group_id, status_filter=status_filter)

    listing_accs = buckets.get(day_idx, [])
    feed_accs: List[Account] = []
    for d, accs in buckets.items():
        if d != day_idx:
            feed_accs.extend(accs)

    day_name = WEEKDAY_LABELS.get(day_idx, "Unknown")

    return {
        "group_id": group_id,
        "target_day_idx": day_idx,
        "target_weekday": day_idx,
        "target_day_name": day_name,
        "weekday_label": day_name,
        "day_en": day_name,
        "total_accounts": sum(len(b) for b in buckets.values()),
        "listing_accounts": listing_accs,
        "feed_accounts": feed_accs,
        "warmup_accounts": feed_accs,
        "buckets": buckets,
    }


def print_rotation_plan_table(plan: Dict[str, Any]):
    """Renders a Rich table summarizing the 7-day partition and today's execution plan."""
    day_idx = plan["target_day_idx"]
    day_name = plan["target_day_name"]
    buckets = plan["buckets"]
    total = plan["total_accounts"]
    group_id = plan.get("group_id", 0)

    table = Table(title=f"📅 7-Day Account Rotation Schedule (Group: {group_id} | Today: {day_name})", show_lines=True)
    table.add_column("Index", justify="center", style="bold cyan")
    table.add_column("Day", style="white")
    table.add_column("Accounts", justify="right", style="green")
    table.add_column("Today's Action", justify="center")
    table.add_column("Sample UIDs (Top 3)", style="dim")

    for i in range(7):
        en = WEEKDAY_LABELS[i]
        count = len(buckets[i])
        sample_uids = ", ".join([a.uid for a in buckets[i][:3]])
        if len(buckets[i]) > 3:
            sample_uids += f" (+{len(buckets[i]) - 3})"

        if i == day_idx:
            day_cell = f"[bold green]▶ {en}[/bold green]"
            action_cell = "[bold red]🔥 SINGLE_LISTING[/bold red]"
        else:
            day_cell = en
            action_cell = "[cyan]🔄 SCROLL_FEED[/cyan]"

        table.add_row(str(i), day_cell, str(count), action_cell, sample_uids)

    console.print(table)

    summary_panel = Panel(
        f"[bold white]Total accounts (group_id = {group_id}):[/bold white] [bold cyan]{total}[/bold cyan]\n"
        f"[bold red]✦ Run single_listing:[/bold red] [bold red]{len(plan['listing_accounts'])}[/bold red] accounts ({day_name})\n"
        f"[bold cyan]✦ Run scroll_feed:[/bold cyan] [bold cyan]{len(plan['feed_accounts'])}[/bold cyan] accounts (remaining 6 days)\n"
        f"[dim]Rotation strategy: Each account posts 1 day/week and scrolls feed the other 6 days to maintain trust & reduce checkpoints.[/dim]",
        title="🎯 Today's Execution Plan",
        style="bright_blue",
    )
    console.print(summary_panel)


def execute_daily_rotation(
    group_id: int = 0,
    target_day: Optional[Any] = None,
    status_filter: str = "live",
    concurrency: int = 1,
    single_listing_group_count: int = 3,
    scroll_feed_swipes: int = 20,
    dry_run: bool = False,
    only_action: Optional[str] = None,  # 'listing' or 'feed' or None (both)
    listing_only: Optional[bool] = None,
    threads: Optional[int] = None,
    property_id: Optional[str] = None,
    use_ai: bool = True,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Executes daily rotation ('single_listing' on target day, 'scroll_feed' on other 6 days)."""
    from src.automation.execution_service import run_account_action

    if threads is not None:
        concurrency = threads
    if listing_only is True and only_action is None:
        only_action = "listing"

    plan = get_daily_rotation_plan(group_id=group_id, target_day=target_day, status_filter=status_filter)
    print_rotation_plan_table(plan)

    if dry_run:
        console.print("[yellow]🔍 [DRY RUN] Preview mode: No actions will be executed on devices/containers.[/yellow]")
        return {"total": 0, "completed": 0, "failed": 0, "dry_run": True}

    recover_orphan_resources(check_live_containers=True)
    ProxyRepository.release_stale_proxies()
    usable_proxies = [p for p in ProxyRepository.list_all() if str(getattr(p.status, "value", p.status)).lower() != "unavailable"]
    if not usable_proxies:
        msg = "No usable proxies registered in database (status != 'unavailable'). Aborting daily rotation (fail-closed)."
        console.print(f"[bold red]❌ {msg}[/bold red]")
        logger.error(msg)
        return {"total": 0, "completed": 0, "failed": 0, "error": msg}

    concurrency = max(1, min(concurrency, len(usable_proxies), MAX_CONCURRENT_REDROID_CONTAINERS))

    listing_accs = plan["listing_accounts"]
    feed_accs = plan["feed_accounts"]
    tasks: List[Tuple[str, str, Dict[str, Any]]] = []

    if only_action in [None, "listing", "single_listing"]:
        for acc in listing_accs:
            params: Dict[str, Any] = {
                "group_count": single_listing_group_count,
                "transaction_type": acc.transaction_type or "rental",
                "use_ai": use_ai,
                "use_v1_product": True,
                "pre_action_dump_dir": str(BASE_DIR / "tests" / "daily_dumpts" / str(acc.uid)),
            }
            if property_id:
                params["property_id"] = property_id
            tasks.append((acc.uid, "single_listing", params))

    if only_action in [None, "feed", "scroll_feed"]:
        for acc in feed_accs:
            tasks.append(
                (
                    acc.uid,
                    "scroll_feed",
                    {
                        "max_swipes": scroll_feed_swipes,
                        "min_delay": 3.0,
                        "max_delay": 8.0,
                        "max_likes": 1,
                        "pre_action_dump_dir": str(BASE_DIR / "tests" / "daily_dumpts" / str(acc.uid)),
                    },
                )
            )

    console.print(
        f"\n[bold green]🚀 Starting execution of {len(tasks)} tasks "
        f"({len(listing_accs)} single_listing + {len(feed_accs)} scroll_feed) "
        f"with Concurrency = {concurrency}...[/bold green]"
    )

    lock = threading.Lock()
    stats: Dict[str, Any] = {"total": len(tasks), "completed": 0, "failed": 0, "active_uids": []}
    if on_progress:
        on_progress(dict(stats))

    def _run_one(uid: str, act: str, params: Dict[str, Any]) -> bool:
        if cancel_event and cancel_event.is_set():
            return False
        with lock:
            stats["active_uids"].append(uid)
            if on_progress:
                on_progress(dict(stats))
        res = run_account_action(
            uid=uid,
            action=act,
            params=params,
            auto_stop=True,
            cancel_event=cancel_event,
        )
        ok = bool(res.get("success"))
        with lock:
            if uid in stats["active_uids"]:
                stats["active_uids"].remove(uid)
            stats["completed" if ok else "failed"] += 1
            if on_progress:
                on_progress(dict(stats))
        return ok

    if concurrency > 1:
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [executor.submit(_run_one, uid, act, params) for (uid, act, params) in tasks]
            for f in futures:
                try:
                    f.result()
                except Exception as e:
                    console.print(f"[bold red]Error running task: {e}[/bold red]")
    else:
        for idx, (uid, act, params) in enumerate(tasks, 1):
            if cancel_event and cancel_event.is_set():
                break
            console.print(f"\n[bold cyan]━━━━━━━━━━━━━ [{idx}/{len(tasks)}] UID: {uid} | Action: {act.upper()} ━━━━━━━━━━━━━[/bold cyan]")
            _run_one(uid, act, params)

    console.print(f"\n[bold green]✅ Daily rotation scenario completed for all {len(tasks)} accounts![/bold green]")
    return stats

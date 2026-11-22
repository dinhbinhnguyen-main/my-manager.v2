"""CLI controller for Automation Scenario Jobs and Live Monitoring."""

import re
import json
import time
import typer
from typing import Optional, List
from rich.console import Console
from rich.table import Table
from rich.live import Live
from rich.panel import Panel

from src.db.repository import AutomationJobRepository, AccountRepository, ProxyRepository, RedroidRepository
from src.core.models import AutomationJob, JobStatus
from src.automation.job_runner import JobRunner
from src.services.redis_tracker import RedisTracker

automation_app = typer.Typer(help="Manage Facebook Automation Jobs & Scenarios.")
console = Console()


@automation_app.command("create-batch")
def create_batch(
    tag: str = typer.Option("default", "--tag", "-t", help="Group tag for scenario (e.g. list_uid_01, list_uid_02)"),
    uids: Optional[str] = typer.Option(None, "--uids", "-u", help="Comma-separated account UIDs"),
    group_id: Optional[int] = typer.Option(None, "--group-id", "-g", help="Account group ID to fetch UIDs from"),
    actions_json: str = typer.Option(..., "--actions", "-a", help="JSON string representing list of actions in scenario"),
    name: str = typer.Option("Scenario Job", "--name", "-n", help="Name of scenario"),
):
    """Creates batch automation jobs for accounts under a scenario group tag."""
    # Validate actions_json
    try:
        actions_list = json.loads(actions_json)
        if not isinstance(actions_list, list) or not actions_list:
            console.print("[red]Error: --actions must be a non-empty JSON list of action objects.[/red]")
            return
        for idx, act in enumerate(actions_list):
            if not isinstance(act, dict):
                console.print(f"[red]Error: Step {idx + 1} in --actions must be a JSON object/dict.[/red]")
                return
            act_name = act.get("action") or act.get("name")
            if not act_name:
                if any(k in act for k in ("max_swipes", "min_delay", "max_delay", "max_likes", "scroll_count")):
                    console.print(
                        f"[yellow]Detected feed scroll parameters without an 'action' field in step {idx + 1}. Auto-adding 'action': 'scroll_feed'...[/yellow]"
                    )
                    act["action"] = "scroll_feed"
                else:
                    console.print(
                        f"[red]Error: Step {idx + 1} in --actions is missing the required 'action' field.\n"
                        f"Example: --actions '[{{\"action\": \"scroll_feed\", \"params\": {{\"max_swipes\": 25}}}}]'[/red]"
                    )
                    return
    except Exception as e:
        console.print(f"[red]Invalid JSON in --actions: {e}[/red]")
        return

    target_uids = []
    if uids:
        raw_uids = [re.sub(r'[\'"\s]', '', u) for u in uids.split(",")]
        target_uids = [u for u in raw_uids if u]
    elif group_id is not None:
        accs = AccountRepository.list_by_group(group_id)
        target_uids = [re.sub(r'[\'"\s]', '', acc.uid) for acc in accs if acc.uid]
    else:
        accs = AccountRepository.list_all()
        target_uids = [re.sub(r'[\'"\s]', '', acc.uid) for acc in accs if acc.uid]

    if not target_uids:
        console.print("[yellow]No accounts found matching criteria.[/yellow]")
        return

    created_count = 0
    for uid in target_uids:
        clean_uid = re.sub(r'[\'"\s]', '', str(uid))
        job = AutomationJob(
            name=f"{name} ({clean_uid})",
            group_tag=tag,
            account_uid=clean_uid,
            actions_json=json.dumps(actions_list),
            status=JobStatus.PENDING,
        )
        AutomationJobRepository.create(job)
        created_count += 1

    console.print(
        f"[bold green]Successfully created {created_count} automation jobs under scenario tag '{tag}'![/bold green]"
    )


@automation_app.command("list")
def list_jobs(
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Filter jobs by group tag (e.g. list_uid_01)"),
    status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by status (pending, running, finished, failed)"),
):
    """Lists automation jobs in database."""
    jobs = AutomationJobRepository.list_jobs(group_tag=tag, status=status)
    if not jobs:
        console.print("[yellow]No automation jobs found.[/yellow]")
        return

    table = Table(title=f"Automation Jobs (Tag: {tag or 'All'}, Status: {status or 'All'})")
    table.add_column("ID", style="cyan", justify="right")
    table.add_column("Tag", style="magenta")
    table.add_column("Account UID", style="green")
    table.add_column("Status", style="bold")
    table.add_column("Current Action", style="blue")
    table.add_column("Container", style="dim")
    table.add_column("Result Message", style="white")

    status_colors = {
        "pending": "yellow",
        "running": "bold blue",
        "finished": "bold green",
        "failed": "bold red",
    }

    for j in jobs:
        st_val = j.status.value if hasattr(j.status, 'value') else str(j.status)
        st_color = status_colors.get(st_val, "white")
        table.add_row(
            str(j.id),
            j.group_tag,
            j.account_uid,
            f"[{st_color}]{st_val}[/{st_color}]",
            j.current_action or "-",
            j.container_id or "-",
            j.result_message or "-",
        )

    console.print(table)


@automation_app.command("run-batch")
def run_batch(
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Scenario tag to run (e.g. list_uid_01)"),
    threads: int = typer.Option(4, "--threads", "-m", help="Max concurrent threads (will be throttled to min(proxies, threads))"),
):
    """Runs pending automation jobs in parallel, automatically resource-throttled by min(proxies, threads)."""
    runner = JobRunner(threads=threads)
    runner.run_batch(group_tag=tag)


@automation_app.command("monitor")
def monitor_live():
    """Live terminal monitoring dashboard powered by Redis / SQLite status updates."""
    progress_cmd(watch=True)


@automation_app.command("progress")
def progress_cmd(
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Filter by group tag (e.g. list_uid_01)"),
    watch: bool = typer.Option(False, "--watch", "-w", help="Continuous live watch mode (auto-refreshes every 2s)"),
    show_system: bool = typer.Option(False, "--system", "-sys", help="Include real-time Redroid containers on Docker and Proxy status tables"),
):
    """Tracking progress dashboard showing completion percentages, active containers, proxies, and live logs."""
    tracker = RedisTracker()

    def build_dashboard():
        from rich.layout import Layout
        from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn
        from src.redroid.manager import RedroidManager

        jobs = AutomationJobRepository.list_jobs(group_tag=tag)
        total_count = len(jobs)

        pending_jobs = [j for j in jobs if (j.status.value if hasattr(j.status, 'value') else j.status) == "pending"]
        running_jobs = [j for j in jobs if (j.status.value if hasattr(j.status, 'value') else j.status) == "running"]
        finished_jobs = [j for j in jobs if (j.status.value if hasattr(j.status, 'value') else j.status) == "finished"]
        failed_jobs = [j for j in jobs if (j.status.value if hasattr(j.status, 'value') else j.status) == "failed"]

        finished_cnt = len(finished_jobs)
        failed_cnt = len(failed_jobs)
        running_cnt = len(running_jobs)
        pending_cnt = len(pending_jobs)
        done_cnt = finished_cnt + failed_cnt

        percent = (done_cnt / total_count * 100) if total_count > 0 else 0.0

        # Summary Header Panel
        summary_text = (
            f"[bold white]Total Jobs:[/bold white] {total_count}  |  "
            f"[bold yellow]Pending:[/bold yellow] {pending_cnt}  |  "
            f"[bold blue]Running:[/bold blue] {running_cnt}  |  "
            f"[bold green]Finished:[/bold green] {finished_cnt}  |  "
            f"[bold red]Failed:[/bold red] {failed_cnt}  |  "
            f"[bold cyan]Progress:[/bold cyan] {percent:.1f}%"
        )
        summary_panel = Panel(summary_text, title=f"📊 Automation Progress Overview (Tag: {tag or 'All'})", style="bright_blue")

        # Table of Jobs
        table = Table(title="⚡ Execution Status & Step Details", expand=True)
        table.add_column("ID", justify="right", style="cyan", width=5)
        table.add_column("Tag", style="magenta", width=12)
        table.add_column("Account UID", style="green", width=16)
        table.add_column("Status", style="bold", width=10)
        table.add_column("Step Progress", style="bright_yellow", width=15)
        table.add_column("Current Action", style="blue", width=18)
        table.add_column("Container ID", style="dim", width=14)
        table.add_column("Live Output / Result Message", style="white")

        status_colors = {
            "pending": "yellow",
            "running": "bold blue",
            "finished": "bold green",
            "failed": "bold red",
        }

        # Check Redis active state first for live updates
        redis_active = {item.get("job_id"): item for item in tracker.get_all_active_jobs()}

        for j in jobs:
            st_val = j.status.value if hasattr(j.status, 'value') else str(j.status)

            # Overlay Redis data if available
            r_data = redis_active.get(str(j.id))
            if r_data:
                st_val = r_data.get("status", st_val)
                step_str = f"Step {r_data.get('current_step', 0)}/{r_data.get('total_steps', 1)}"
                cur_act = r_data.get("current_action", j.current_action or "-")
                c_id = r_data.get("container_id", j.container_id or "-")
                msg = r_data.get("message", j.result_message or "-")
            else:
                actions_cnt = len(json.loads(j.actions_json)) if j.actions_json else 1
                step_str = f"Step {j.current_step_index + 1}/{actions_cnt}" if st_val == "running" else f"{j.current_step_index}/{actions_cnt}"
                cur_act = j.current_action or "-"
                c_id = j.container_id or "-"
                msg = j.result_message or "-"

            st_color = status_colors.get(st_val, "white")
            table.add_row(
                str(j.id),
                j.group_tag,
                j.account_uid,
                f"[{st_color}]{st_val}[/{st_color}]",
                step_str,
                cur_act,
                c_id[:12] if c_id != "-" else "-",
                msg,
            )

        from rich.console import Group
        components = [summary_panel, table]

        if show_system:
            # 1. Redroid Containers Real-Time Status Table
            redroid_mgr = RedroidManager()
            instances = RedroidRepository.list_all()

            c_table = Table(title="🐳 Real-Time Redroid Containers on Docker", expand=True)
            c_table.add_column("Container Name", style="magenta")
            c_table.add_column("ADB Port", style="yellow", justify="right")
            c_table.add_column("Bound FB UID", style="green")
            c_table.add_column("Docker Live Status", style="bold")

            for inst in instances:
                live_st = redroid_mgr.get_live_docker_status(inst.container_name)
                st_str = "[bold green]● running[/bold green]" if live_st == "running" else ("[bold yellow]■ stopped[/bold yellow]" if live_st == "stopped" else "[bold red]✖ not found[/bold red]")
                c_table.add_row(
                    inst.container_name,
                    str(inst.adb_port),
                    inst.account_uid or "-",
                    st_str,
                )

            # 2. Proxy Status Overview Table
            all_proxies = ProxyRepository.list_all()
            avail_p = [p for p in all_proxies if (p.status.value if hasattr(p.status, 'value') else str(p.status)) == "available"]
            work_p = [p for p in all_proxies if (p.status.value if hasattr(p.status, 'value') else str(p.status)) == "working"]
            unavail_p = [p for p in all_proxies if (p.status.value if hasattr(p.status, 'value') else str(p.status)) == "unavailable"]

            p_summary = (
                f"[bold white]Total Registered Proxies:[/bold white] {len(all_proxies)}  |  "
                f"[bold green]Available:[/bold green] {len(avail_p)}  |  "
                f"[bold blue]Busy/Working:[/bold blue] {len(work_p)}  |  "
                f"[bold red]Unavailable/Error:[/bold red] {len(unavail_p)}"
            )
            proxy_panel = Panel(p_summary, title="🌐 Proxy Pool Real-Time Status", style="bright_magenta")

            p_table = Table(title="🌐 Active Proxy Pool Allocation Details", expand=True)
            p_table.add_column("ID", justify="right", style="cyan", width=5)
            p_table.add_column("Proxy Name / URL", style="white")
            p_table.add_column("Status", style="bold")
            p_table.add_column("Current Rotated IP", style="yellow")
            p_table.add_column("Assigned Account UID", style="green")

            for p in all_proxies:
                p_st = p.status.value if hasattr(p.status, 'value') else str(p.status)
                if p_st == "available":
                    p_st_str = "[bold green]available[/bold green]"
                elif p_st == "working":
                    p_st_str = "[bold blue]working[/bold blue]"
                else:
                    p_st_str = "[bold red]unavailable[/bold red]"

                p_table.add_row(
                    str(p.id),
                    p.name or p.url[:40],
                    p_st_str,
                    p.current_proxy_http or "-",
                    p.assigned_account_uid or "-",
                )

            components.extend([c_table, proxy_panel, p_table])

        return Group(*components)

    if watch:
        console.print("[bold cyan]Starting Live Progress Monitor (Press Ctrl+C to exit)...[/bold cyan]")
        try:
            with Live(build_dashboard(), refresh_per_second=2) as live:
                while True:
                    time.sleep(1.0)
                    live.update(build_dashboard())
        except KeyboardInterrupt:
            console.print("\n[yellow]Monitor stopped.[/yellow]")
    else:
        console.print(build_dashboard())


@automation_app.command("delete")
def delete_jobs(
    target: Optional[str] = typer.Argument(None, help="Job ID, Tag, or Account UID to delete"),
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Delete all jobs matching this group tag"),
    status: Optional[str] = typer.Option(None, "--status", "-s", help="Delete jobs with status (pending, running, finished, failed)"),
    clear_completed: bool = typer.Option(False, "--clear", "-c", help="Clear all completed (finished / failed) jobs"),
    delete_all: bool = typer.Option(False, "--all", help="Clear all automation jobs from database"),
):
    """Delete automation job(s) by ID, group tag, or clear completed jobs."""
    if delete_all:
        deleted = AutomationJobRepository.delete()
        console.print(f"[bold red]Cleared all {deleted} automation jobs from database.[/bold red]")
        return

    if clear_completed:
        d1 = AutomationJobRepository.delete(status="finished")
        d2 = AutomationJobRepository.delete(status="failed")
        console.print(f"[bold green]Cleared {d1 + d2} completed jobs ({d1} finished, {d2} failed).[/bold green]")
        return

    if not target and not tag and not status:
        console.print("[bold red]Please specify a Job ID/Tag, pass --tag, --status, --clear, or --all.[/bold red]")
        return


@automation_app.command("reset")
def reset_jobs(
    target: Optional[str] = typer.Argument(None, help="Job ID, Tag, Account UID, or 'all' to reset all jobs"),
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Reset all jobs matching this group tag"),
    status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by current status to reset (e.g. failed, finished)"),
    reset_failed: bool = typer.Option(False, "--failed", "-f", help="Reset all failed jobs back to pending"),
    reset_all: bool = typer.Option(False, "--all", help="Reset all jobs in database back to pending"),
):
    """Reset / Refresh automation job(s) back to 'pending' status regardless of current status."""
    is_all = reset_all or (target and str(target).lower() == "all")

    if is_all:
        count = AutomationJobRepository.reset()
        console.print(f"[bold green]Successfully reset ALL {count} jobs in database back to 'pending'![/bold green]")
        return

    if reset_failed:
        count = AutomationJobRepository.reset(group_tag=tag, status_filter="failed")
        console.print(f"[bold green]Successfully reset {count} failed jobs back to 'pending'![/bold green]")
        return

    selected_tag = tag or target
    if not selected_tag and not status:
        console.print("[bold red]Please specify a Tag/Job ID/UID, 'all', or pass --tag, --status, --failed, --all.[/bold red]")
        return

    if tag:
        count = AutomationJobRepository.reset(group_tag=tag, status_filter=status)
        console.print(f"[bold green]Successfully reset {count} job(s) under tag '{tag}' back to 'pending'![/bold green]")
    else:
        count = AutomationJobRepository.reset(target=target, status_filter=status)
        console.print(f"[bold green]Successfully reset {count} job(s) for target '{target}' back to 'pending'![/bold green]")


@automation_app.command("refresh")
def refresh_jobs(
    target: Optional[str] = typer.Argument(None, help="Job ID, Tag, Account UID, or 'all' to refresh"),
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Refresh all jobs matching this group tag"),
    status: Optional[str] = typer.Option(None, "--status", "-s", help="Filter by current status to refresh"),
    reset_failed: bool = typer.Option(False, "--failed", "-f", help="Refresh all failed jobs back to pending"),
    reset_all: bool = typer.Option(False, "--all", help="Refresh all jobs in database back to pending"),
):
    """Alias for reset: Refresh automation job(s) back to 'pending' status regardless of current status."""
    reset_jobs(target=target, tag=tag, status=status, reset_failed=reset_failed, reset_all=reset_all)

ACTION_REGISTRY = {
    "login": {
        "name": "login",
        "aliases": ["fb_login"],
        "summary": "Automated Facebook login & 2FA TOTP bypass",
        "description": "Launches Facebook app, enters UID/Password, and generates OTP code from DB 2FA secret key to log in and preserve session.",
        "params": [
            {"name": "None", "type": "N/A", "required": False, "default": "N/A", "desc": "Uses UID, Password, and 2FA secret stored in DB Account."}
        ],
        "single_cli": 'python main-cli.py run action --action login --uids "61599900011122"',
        "script_json": '{"action": "login"}',
    },
    "scroll_feed": {
        "name": "scroll_feed",
        "aliases": ["warmup", "scroll", "fb_scroll_feed"],
        "summary": "Account Nurturing: Human-like feed browsing, reading posts, reacting & viewing comments",
        "description": "Browses Facebook Feed, randomly scrolls up/down, clicks 'See more', reacts to posts, and explores comments to boost account trust score.",
        "params": [
            {"name": "max_swipes", "type": "int", "required": False, "default": "20", "desc": "Total number of feed scroll swipes"},
            {"name": "min_delay", "type": "float", "required": False, "default": "3.0", "desc": "Minimum post reading delay (seconds)"},
            {"name": "max_delay", "type": "float", "required": False, "default": "8.0", "desc": "Maximum post reading delay (seconds)"},
            {"name": "max_likes", "type": "int", "required": False, "default": "3", "desc": "Maximum random post likes/reactions"}
        ],
        "single_cli": 'python main-cli.py run action --action scroll_feed --uids "61599900011122"',
        "script_json": '{"action": "scroll_feed", "params": {"max_swipes": 30, "min_delay": 3.0, "max_delay": 8.0, "max_likes": 3}}',
    },
    "marketplace": {
        "name": "marketplace",
        "aliases": ["marketplace_post", "fb_marketplace"],
        "summary": "List Real Estate on Facebook Marketplace with Gemini AI",
        "description": "Fetches latest real estate listing from v1 DB, rewrites Title & Description with Gemini AI adhering to Meta anti-spam policies, pushes photos to gallery and lists on Marketplace.",
        "params": [
            {"name": "transaction_type", "type": "str", "required": False, "default": '"sale"', "desc": "Transaction type: 'sale' or 'rent'"},
            {"name": "use_ai", "type": "bool", "required": False, "default": "true", "desc": "Use Gemini AI to rewrite listing content and prevent duplicate flagging"}
        ],
        "single_cli": 'python main-cli.py run action --action marketplace --uids "61599900011122"',
        "script_json": '{"action": "marketplace", "params": {"transaction_type": "sale", "use_ai": true}}',
    },
    "join_group": {
        "name": "join_group",
        "aliases": ["fb_join_group"],
        "summary": "Join Facebook Groups by Keyword or Deeplink",
        "description": "Searches Facebook Groups by keyword and automatically joins up to group_count groups, or joins directly via group_id.",
        "params": [
            {"name": "keyword", "type": "str", "required": False, "default": "N/A", "desc": "Search keyword for finding groups (e.g., 'real estate dalat')"},
            {"name": "group_count", "type": "int", "required": False, "default": "3", "desc": "Number of groups to join when searching by keyword"},
            {"name": "group_id", "type": "str", "required": False, "default": "N/A", "desc": "Target Facebook Group ID for direct join (e.g., '123456789')"}
        ],
        "single_cli": 'python main-cli.py run action --action join_group --uids "61599900011122"',
        "script_json": '{"action": "join_group", "params": {"keyword": "real estate dalat", "group_count": 3}}',
    },
    "post_group": {
        "name": "post_group",
        "aliases": ["fb_post_group"],
        "summary": "Post text and photos into a Facebook Group",
        "description": "Accesses specified Facebook Group via deeplink, inputs post text, and uploads images from host computer.",
        "params": [
            {"name": "group_id", "type": "str", "required": True, "default": "N/A", "desc": "Target Facebook Group ID (e.g., '123456789')"},
            {"name": "content", "type": "str", "required": False, "default": '"Real estate post"', "desc": "Post text body content"},
            {"name": "image_paths", "type": "list[str]", "required": False, "default": "[]", "desc": "List of host image file paths to upload"}
        ],
        "single_cli": 'python main-cli.py run action --action post_group --uids "61599900011122"',
        "script_json": '{"action": "post_group", "params": {"group_id": "123456789", "content": "Selling house directly."}}',
    },
    "list_group_share": {
        "name": "list_group_share",
        "aliases": ["group_share", "fb_list_group_share"],
        "summary": "7-step Real Estate Pipeline: Buy/Sell Group Listing & Top-Group Cross-Sharing",
        "description": "Navigates to primary group -> Clicks 'What are you selling' -> Uploads host images to gallery -> Gemini AI rewrites listing -> Proceeds to Next and selects Marketplace -> Selects target cross-sharing groups -> Publishes listing.",
        "params": [
            {"name": "group_ids", "type": "list[str]", "required": True, "default": "N/A", "desc": "List of target Group IDs for cross-sharing (e.g. ['111222', '333444'])"},
            {"name": "use_v1_product", "type": "bool", "required": False, "default": "true", "desc": "Fetch random real estate listing from v1 DB"},
            {"name": "use_ai", "type": "bool", "required": False, "default": "true", "desc": "Use Gemini AI to rewrite UPPERCASE Title & 5-angle anti-spam Description"},
            {"name": "share_groups_count", "type": "int", "required": False, "default": "20", "desc": "Limit max cross-share groups (e.g. 5, 10, or 0 to skip). Alias: max_share_groups"},
            {"name": "custom_content", "type": "str", "required": False, "default": "None", "desc": "Custom text body override instead of v1/AI"}
        ],
        "single_cli": 'python main-cli.py run action --action group_share --uids "61599900011122" --auto-stop',
        "script_json": '{"action": "list_group_share", "params": {"group_ids": ["111222", "333444"], "use_ai": true}}',
    },
    "discussion_group": {
        "name": "discussion_group",
        "aliases": ["fb_discussion_group", "discussion", "post_discussion_group"],
        "summary": "10-step Real Estate Discussion Group Post with AI Rewrite & Gallery Images",
        "description": "Opens Groups tab list via deeplink -> Selects random group matching transaction_type -> Clicks 'Write something...' -> Pastes Gemini AI rewritten discussion content -> Uploads pushed images from gallery -> Publishes discussion post.",
        "params": [
            {"name": "use_v1_product", "type": "bool", "required": False, "default": "true", "desc": "Fetch random real estate listing from v1 DB"},
            {"name": "use_ai", "type": "bool", "required": False, "default": "true", "desc": "Use Gemini AI to rewrite discussion post into natural, engaging Vietnamese"},
            {"name": "group_id", "type": "str", "required": False, "default": "None", "desc": "Optional specific Group ID override (e.g. '123456789')"},
            {"name": "custom_content", "type": "str", "required": False, "default": "None", "desc": "Custom text body override instead of v1/AI"},
            {"name": "image_paths", "type": "list[str]", "required": False, "default": "[]", "desc": "Custom image paths list override"}
        ],
        "single_cli": 'python main-cli.py run action --action discussion_group --uids "61599900011122" --auto-stop',
        "script_json": '{"action": "discussion_group", "params": {"use_v1_product": true, "use_ai": true}}',
    },
    "reel_interactions": {
        "name": "reel_interactions",
        "aliases": ["fb_reel_interactions", "reel", "fb_reel", "reels"],
        "summary": "Full Facebook Reel Interactions: Deeplink, Watch 15s, Like, Save, Comment, and Share to Groups",
        "description": "Opens reel via direct intent URI handler deeplink -> Delays 15s watching simulation -> Analyzes & clicks Like (skips if already liked) -> Saves reel to collection and returns -> Posts comment and returns -> Shares reel to specified number of Facebook groups.",
        "params": [
            {"name": "reel_id", "type": "str", "required": True, "default": "N/A", "desc": "Facebook Reel ID (e.g. '3046151639050612')"},
            {"name": "like", "type": "bool", "required": False, "default": "true", "desc": "Like the reel (skips if already liked)"},
            {"name": "comment", "type": "bool", "required": False, "default": "false", "desc": "Post a comment on the reel"},
            {"name": "comment_content", "type": "str", "required": False, "default": '""', "desc": "Text content of the comment"},
            {"name": "share", "type": "bool", "required": False, "default": "false", "desc": "Share the reel to Facebook groups"},
            {"name": "share_num", "type": "int", "required": False, "default": "1", "desc": "Number of groups to share to (max 10)"},
            {"name": "save", "type": "bool", "required": False, "default": "false", "desc": "Save the reel to collections"},
            {"name": "watch_delay", "type": "float", "required": False, "default": "15.0", "desc": "Seconds to delay simulating watching the reel"}
        ],
        "single_cli": 'python main-cli.py run reel-interactions --reel-id "3046151639050612" --uids "61588749472767" --like --comment --comment-content "Great video" --share --share-num 1 --save',
        "script_json": '{"action": "reel_interactions", "params": {"reel_id": "3046151639050612", "like": true, "comment": true, "comment_content": "Awesome", "share": true, "share_num": 1, "save": true}}',
    },
    "open_facebook_scrcpy": {
        "name": "open_facebook_scrcpy",
        "aliases": ["open_scrcpy", "open_facebook", "open_app", "fb_scrcpy"],
        "summary": "Start container (with available proxy) -> Launch Scrcpy -> Launch Facebook app. Closing Scrcpy auto-stops container & proceeds to next.",
        "description": "Takes a list of UIDs, sequentially starts container with an available proxy, opens corresponding Scrcpy window and launches Facebook app. When Scrcpy window is closed, automatically stops container, releases proxy, and starts container for the next UID.",
        "params": [
            {"name": "deeplink", "type": "str", "required": False, "default": '"fb://feed"', "desc": "Deeplink to open Facebook (default: fb://feed)"},
            {"name": "wait_for_close", "type": "bool", "required": False, "default": "true", "desc": "Wait for Scrcpy window to close before stopping container and moving to next UID"}
        ],
        "single_cli": 'python main-cli.py run open-facebook --uids "61588749472767,61588749472768"',
        "script_json": '{"action": "open_facebook_scrcpy", "params": {"deeplink": "fb://feed"}}',
    },
    "check_group_limit": {
        "name": "check_group_limit",
        "aliases": ["check_limit", "group_limit", "fb_check_limit"],
        "summary": "Check group posting restrictions, action blocks, and identity confirmation requirements",
        "description": "Opens Groups tab or target group -> Scans for identity confirmation ('Confirm identity' / video selfie) or posting action block dialogs -> Attempts to open composer -> Updates account status to 'limited' with note='Confirm identify' if restricted.",
        "params": [
            {"name": "group_id", "type": "str", "required": False, "default": "None", "desc": "Optional specific group ID to test posting against"},
            {"name": "timeout", "type": "int", "required": False, "default": "15", "desc": "Seconds to wait for pages to load"}
        ],
        "single_cli": 'python main-cli.py check-limit --uids "61599900011122"',
        "script_json": '{"action": "check_group_limit", "params": {}}',
    },
}


@automation_app.command("actions")
def actions_guide(
    name: Optional[str] = typer.Argument(None, help="Name of specific action to show detailed guide (e.g. warmup, group_share)"),
):
    """Guide for all Facebook automation actions, input parameters, single-run CLI, and scenario script usage."""
    if name:
        target_key = name.lower().strip()
        matched = None
        for key, act_info in ACTION_REGISTRY.items():
            if target_key == key or target_key in act_info["aliases"]:
                matched = act_info
                break

        if not matched:
            console.print(f"[bold red]Action '{name}' not found. Run 'python main-cli.py actions' to view all available actions.[/bold red]")
            return

        # Show detailed panel for single action
        console.print(Panel(f"[bold cyan]Action Name:[/bold cyan] [bold white]{matched['name']}[/bold white]\n[bold yellow]Aliases:[/bold yellow] {', '.join(matched['aliases'])}\n\n[white]{matched['description']}[/white]", title=f"📘 Facebook Action Guide: {matched['name']}", style="blue"))

        # Params table
        p_table = Table(title="Input Parameters Specification", expand=True)
        p_table.add_column("Parameter Name", style="cyan")
        p_table.add_column("Data Type", style="yellow")
        p_table.add_column("Required", style="bold")
        p_table.add_column("Default Value", style="magenta")
        p_table.add_column("Description", style="white")

        for p in matched["params"]:
            req_str = "[bold red]YES[/bold red]" if p["required"] else "[green]NO[/green]"
            p_table.add_row(p["name"], p["type"], req_str, str(p["default"]), p["desc"])
        console.print(p_table)

        # Examples
        console.print("\n[bold green]1. Single Action CLI Execution:[/bold green]")
        console.print(f"  [cyan]{matched['single_cli']}[/cyan]")

        console.print("\n[bold green]2. Batch Scenario Script Execution (JSON):[/bold green]")
        console.print(f"  [yellow]{matched['script_json']}[/yellow]")
        console.print("\n  [dim]Example creating a complete batch scenario:[/dim]")
        console.print(f"  [cyan]python main-cli.py automation create-batch --tag my_tag --uids \"10001\" --actions '[{matched['script_json']}]'[/cyan]\n")
        return

    # List all actions
    table = Table(title="📋 Facebook Automation Actions Registry", show_lines=True, expand=True)
    table.add_column("Action Name", style="bold cyan", width=16)
    table.add_column("Aliases", style="yellow", width=22)
    table.add_column("Required Params", style="bold red", width=18)
    table.add_column("Summary / Functionality Description", style="white")

    for key, act_info in ACTION_REGISTRY.items():
        req_params = [p["name"] for p in act_info["params"] if p["required"]]
        req_str = ", ".join(req_params) if req_params else "None"
        table.add_row(
            act_info["name"],
            ", ".join(act_info["aliases"]),
            req_str,
            act_info["summary"],
        )

    console.print(table)
    console.print("\n[bold yellow]💡 Tip:[/bold yellow] Run [cyan]python main-cli.py actions <action_name>[/cyan] (e.g. [cyan]python main-cli.py actions group_share[/cyan]) to view full parameter documentation and script usage examples!")




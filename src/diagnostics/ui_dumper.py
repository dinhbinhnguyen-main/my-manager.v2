#!/usr/bin/env python3
"""UI Hierarchy Dump & Screenshot Tool for Redroid & Android Devices."""

import argparse
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uiautomator2 as u2
from adbutils import adb

from src.core.constants import BASE_DIR, DB_PATH, DUMPS_DIR, get_adb_host

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False

logger = logging.getLogger(__name__)
console = Console() if RICH_AVAILABLE else None


def resolve_port_from_uid(uid: str) -> Optional[int]:
    """Looks up ADB port for a given Facebook UID from data/manager.db."""
    if not DB_PATH.exists():
        return None
    conn = sqlite3.connect(str(DB_PATH))
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT adb_port FROM redroid_instances WHERE account_uid = ? LIMIT 1", (str(uid),))
        row = cursor.fetchone()
        if row and row[0]:
            return int(row[0])
        cursor.execute(
            """SELECT r.adb_port FROM redroid_instances r
               JOIN accounts a ON a.container_id = r.container_id
               WHERE a.uid = ? LIMIT 1""",
            (str(uid),),
        )
        row = cursor.fetchone()
        if row and row[0]:
            return int(row[0])
    except Exception as e:
        if console:
            console.print(f"[yellow]⚠️ Could not query manager.db: {e}[/yellow]")
        else:
            print(f"⚠️ Could not query manager.db: {e}")
    finally:
        conn.close()
    return None


def ensure_adb_connected(port: int, host: Optional[str] = None) -> str:
    """Runs adb connect on the target port if not already connected."""
    device_serial = f"{host or get_adb_host()}:{port}"
    try:
        subprocess.run(["adb", "connect", device_serial], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
    except Exception:
        pass
    return device_serial


def get_available_devices() -> List[str]:
    """Retrieves list of connected ADB device serials."""
    try:
        return [d.serial for d in adb.device_list()]
    except Exception:
        pass
    try:
        out = subprocess.check_output(["adb", "devices"], universal_newlines=True)
        devices = []
        for line in out.strip().split("\n")[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return devices
    except Exception:
        return []


def parse_bounds(bounds_str: str) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
    """Parses bounds string '[x1,y1][x2,y2]' into ((center_x, center_y), (width, height))."""
    match = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds_str)
    if match:
        x1, y1, x2, y2 = map(int, match.groups())
        return ((x1 + x2) // 2, (y1 + y2) // 2), (x2 - x1, y2 - y1)
    return None, None


def parse_hierarchy_node(node: ET.Element, depth: int = 0) -> List[Dict[str, Any]]:
    """Recursively parses XML node into structured element dictionaries."""
    elements = []
    attrib = node.attrib

    class_name = attrib.get("class", "")
    resource_id = attrib.get("resource-id", "")
    text = attrib.get("text", "")
    desc = attrib.get("content-desc", "")
    clickable = attrib.get("clickable", "false").lower() == "true"
    enabled = attrib.get("enabled", "true").lower() == "true"
    checked = attrib.get("checked", "false").lower() == "true"
    scrollable = attrib.get("scrollable", "false").lower() == "true"
    focusable = attrib.get("focusable", "false").lower() == "true"
    bounds = attrib.get("bounds", "")

    center, size = parse_bounds(bounds)
    short_class = class_name.split(".")[-1] if class_name else ""

    has_info = bool(
        text
        or desc
        or resource_id
        or (clickable and class_name not in ["android.view.View", "android.widget.FrameLayout", "android.view.ViewGroup"])
        or focusable
    )

    if has_info:
        suggested_selector = ""
        xpath_selector = ""
        if resource_id:
            suggested_selector = f'd(resourceId="{resource_id}")'
            xpath_selector = f'//*[@resource-id="{resource_id}"]'
        elif text:
            clean_text = text.replace('"', '\\"')
            suggested_selector = f'd(text="{clean_text}")'
            xpath_selector = f'//*[@text="{clean_text}"]'
        elif desc:
            clean_desc = desc.replace('"', '\\"')
            suggested_selector = f'd(description="{clean_desc}")'
            xpath_selector = f'//*[@content-desc="{clean_desc}"]'
        elif short_class:
            suggested_selector = f'd(className="{class_name}")'

        elements.append(
            {
                "class": class_name,
                "short_class": short_class,
                "resource_id": resource_id,
                "text": text,
                "content_desc": desc,
                "clickable": clickable,
                "enabled": enabled,
                "checked": checked,
                "scrollable": scrollable,
                "bounds": bounds,
                "center": list(center) if center else None,
                "size": list(size) if size else None,
                "suggested_selector": suggested_selector,
                "xpath": xpath_selector,
            }
        )

    for child in node:
        elements.extend(parse_hierarchy_node(child, depth + 1))

    return elements


def dump_bot_view(
    bot: Any,
    output_dir: Path,
    account_uid: Optional[str] = None,
    step_name: str = "step",
    mirror_to_latest: bool = False,
) -> bool:
    """Dumps UI hierarchy (dumped_view.xml, dumped_view.json, dumped_screen.png) to output_dir."""
    try:
        uid = str(
            account_uid
            or getattr(bot, "account_uid", None)
            or getattr(bot, "device_id", None)
            or getattr(bot, "adb_port", "device")
        )
        timestamp = time.strftime("%Y%m%d_%H%M%S")

        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        log_fn = getattr(bot, "log", logger.info)
        if not getattr(bot, "d", None):
            log_fn("⚠️ UIAutomator2 device is not connected, cannot dump screen.")
            return False

        xml_dump = bot.d.dump_hierarchy()
        xml_file = output_dir / "dumped_view.xml"
        json_file = output_dir / "dumped_view.json"
        png_file = output_dir / "dumped_screen.png"

        xml_file.write_text(xml_dump, encoding="utf-8")

        root = ET.fromstring(xml_dump)
        elements = parse_hierarchy_node(root)

        app_info = {}
        try:
            app_info = bot.d.app_current()
        except Exception:
            pass

        json_file.write_text(
            json.dumps(
                {
                    "adb_port": getattr(bot, "adb_port", None),
                    "device_id": getattr(bot, "device_id", None),
                    "account_uid": uid,
                    "step": step_name,
                    "timestamp": timestamp,
                    "current_app": app_info,
                    "total_elements": len(elements),
                    "elements": elements,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        try:
            bot.d.screenshot(str(png_file))
        except Exception as se:
            log_fn(f"⚠️ Could not capture screenshot: {se}")

        if mirror_to_latest:
            try:
                latest_dir = DUMPS_DIR / "latest"
                latest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(xml_file, latest_dir / "dumped_view.xml")
                shutil.copy2(json_file, latest_dir / "dumped_view.json")
                if png_file.exists():
                    shutil.copy2(png_file, latest_dir / "dumped_screen.png")
            except Exception:
                pass

        log_fn(f"💾 Successfully saved UI diagnostics to: {output_dir}")
        return True
    except Exception as dump_err:
        logger.error(f"Error dumping diagnostics ({account_uid} - {step_name}): {dump_err}")
        return False


def dump_error_view(bot: Any, account_uid: Optional[str] = None, step_name: str = "unknown_step") -> None:
    """Dumps UI hierarchy (XML, JSON, Screenshot) to data/dumps/errors/ and mirrors to data/dumps/latest/."""
    uid = str(
        account_uid
        or getattr(bot, "account_uid", None)
        or getattr(bot, "device_id", None)
        or getattr(bot, "adb_port", "device")
    )
    safe_uid = re.sub(r"[^\w\-_\.]", "_", uid)
    safe_step = re.sub(r"[^\w\-_\.]", "_", str(step_name))
    output_dir = DUMPS_DIR / "errors" / f"{safe_uid}_{safe_step}"

    log_fn = getattr(bot, "log", logger.info)
    log_fn(f"📸 [ERROR DUMP] Missing element / error at [{step_name}]. Auto-dumping UI to {output_dir}...")
    dump_bot_view(bot, output_dir=output_dir, account_uid=uid, step_name=step_name, mirror_to_latest=True)


def dump_step_view(bot: Any, tag: str = "after_step") -> None:
    """Dumps UI hierarchy (XML, JSON, Screenshot) to data/dumps/ for step analysis."""
    dump_error_view(bot, step_name=tag)


def dump_screen(
    device_target: str,
    output_dir_name: str = "dumps",
    take_screenshot: bool = True,
    tag: Optional[str] = None,
) -> Dict[str, Any]:
    """Connects to the specified target (port or serial), captures XML + PNG, parses elements, and saves to data/dumps/."""
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    folder_name = f"{tag}_{timestamp}" if tag else timestamp
    base_dumps_dir = DUMPS_DIR if output_dir_name == "dumps" else (BASE_DIR / "data" / output_dir_name)
    output_dir = base_dumps_dir / folder_name
    output_dir.mkdir(parents=True, exist_ok=True)

    latest_dir = base_dumps_dir / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)

    msg = f"Connecting to Android Device / Redroid on: {device_target}"
    if console:
        console.print(Panel(f"[bold cyan]{msg}[/bold cyan]\n[dim]Target Folder: {output_dir}[/dim]", title="📱 UI Dump Tool"))
    else:
        print(f"\n=== {msg} ===\nTarget: {output_dir}")

    try:
        d = u2.connect(device_target)
        _ = d.info
    except Exception as e:
        err_msg = f"❌ Failed to connect to '{device_target}': {e}"
        if console:
            console.print(f"[bold red]{err_msg}[/bold red]")
        else:
            print(err_msg)
        return {}

    app_info = {}
    try:
        app_info = d.app_current()
    except Exception:
        pass

    xml_dump = d.dump_hierarchy()
    xml_file = output_dir / "dumped_view.xml"
    xml_file.write_text(xml_dump, encoding="utf-8")

    root = ET.fromstring(xml_dump)
    elements = parse_hierarchy_node(root)

    json_file = output_dir / "dumped_view.json"
    json_file.write_text(
        json.dumps(
            {
                "device": device_target,
                "timestamp": timestamp,
                "app_current": app_info,
                "total_elements": len(elements),
                "elements": elements,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    png_file = output_dir / "dumped_screen.png"
    if take_screenshot:
        try:
            d.screenshot(str(png_file))
        except Exception as e:
            if console:
                console.print(f"[yellow]⚠️ Failed to capture screenshot: {e}[/yellow]")
            else:
                print(f"⚠️ Failed to capture screenshot: {e}")

    try:
        shutil.copy2(xml_file, latest_dir / "dumped_view.xml")
        shutil.copy2(json_file, latest_dir / "dumped_view.json")
        if png_file.exists():
            shutil.copy2(png_file, latest_dir / "dumped_screen.png")
    except Exception:
        pass

    if RICH_AVAILABLE:
        table = Table(title=f"Detected UI Elements ({len(elements)} items)", box=box.ROUNDED)
        table.add_column("#", style="dim", width=4)
        table.add_column("Widget", style="cyan", width=18)
        table.add_column("Text / Content-Desc", style="bold white", width=34)
        table.add_column("Resource-ID", style="yellow", width=22)
        table.add_column("Click", style="green", width=6)
        table.add_column("Center", style="magenta", width=12)
        table.add_column("Suggested Selector", style="dim white", width=35)

        for idx, el in enumerate(elements, start=1):
            content = (el["text"] or el["content_desc"] or "")[:32]
            res_id = el["resource_id"]
            if len(res_id) > 20:
                res_id = "..." + res_id[-18:]
            clk_str = "[bold green]YES[/bold green]" if el["clickable"] else "[dim]NO[/dim]"
            center_str = f"({el['center'][0]},{el['center'][1]})" if el["center"] else ""
            selector_str = (el["suggested_selector"] or "")[:33]
            table.add_row(str(idx), el["short_class"], content, res_id, clk_str, center_str, selector_str)
        console.print(table)
    else:
        print(f"Dumped {len(elements)} elements to: {output_dir}")

    return {
        "output_dir": str(output_dir),
        "xml_file": str(xml_file),
        "json_file": str(json_file),
        "png_file": str(png_file) if png_file.exists() else None,
        "total_elements": len(elements),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Dump screen screenshot, XML hierarchy, and interactive elements")
    parser.add_argument("-p", "--port", type=str, default=None, help="ADB Port of device")
    parser.add_argument("-u", "--uid", type=str, default=None, help="Facebook UID")
    parser.add_argument("-d", "--device", type=str, default=None, help="ADB Serial of device")
    parser.add_argument("--tag", type=str, default=None, help="Optional tag for output folder")
    parser.add_argument("--no-photo", action="store_true", help="Skip capturing screenshot PNG")
    parser.add_argument("--dir", type=str, default="dumps", help="Subdirectory inside data/ for output (default: dumps)")

    args = parser.parse_args()
    target = None

    if args.uid:
        resolved_port = resolve_port_from_uid(args.uid)
        if not resolved_port:
            sys.exit(1)
        target = ensure_adb_connected(resolved_port)
    elif args.port:
        port_clean = str(args.port).strip()
        if ":" in port_clean:
            host, p_str = port_clean.split(":", 1)
            target = ensure_adb_connected(int(p_str), host=host)
        else:
            target = ensure_adb_connected(int(port_clean))
    elif args.device:
        target = args.device
    else:
        available = get_available_devices()
        if not available:
            sys.exit(1)
        target = available[0]

    dump_screen(
        device_target=target,
        output_dir_name=args.dir,
        take_screenshot=not args.no_photo,
        tag=args.tag or (f"port_{args.port}" if args.port else None),
    )


if __name__ == "__main__":
    main()

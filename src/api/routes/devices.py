"""Devices (Redroid Containers), Scrcpy Window Control, APK Install, and UI Dump endpoints."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from src.core.constants import BASE_DIR, DEFAULT_FB_APK_PATH, DUMPS_DIR, FB_KATANA_PACKAGE
from src.db.repository import AccountRepository, ProxyRepository, RedroidRepository
from src.redroid.manager import RedroidManager
from src.redroid.scrcpy_manager import ScrcpyManager
from src.redroid.proxy_configurator import ContainerProxyConfigurator
from src.automation.task_manager import task_manager, ManagedRun
from src.automation.adb_client import ADBClient

router = APIRouter(prefix="/api/devices", tags=["devices"])


class DeviceCreateRequest(BaseModel):
    uid: str
    install_apk: bool = True
    apk_path: Optional[str] = None
    use_proxy: bool = True


class DeviceStartRequest(BaseModel):
    use_proxy: bool = True
    proxy_url: Optional[str] = None


class InstallApkRequest(BaseModel):
    uids: Optional[List[str]] = None
    all_accounts: bool = False
    apk_path: Optional[str] = None
    threads: int = 2


class ScrcpyActionRequest(BaseModel):
    action: str  # open | close | tile_all | hide_keyboard | paste_text
    text: Optional[str] = None
    open_fb: bool = False


def _resolve_instance(target: str):
    inst = RedroidRepository.get_by_account_uid(target)
    if inst:
        return inst
    for row in RedroidRepository.list_all():
        if row.container_name == target or row.container_id == target or str(row.adb_port) == str(target):
            return row
    return None


@router.get("")
def list_devices():
    mgr = RedroidManager()
    scrcpy_mgr = ScrcpyManager()
    instances = RedroidRepository.list_all()
    try:
        running_names = mgr.get_running_container_names()
    except Exception:
        running_names = set()
    try:
        scrcpy_pids = scrcpy_mgr.get_running_scrcpy_pids()
    except Exception:
        scrcpy_pids = {}

    items = []
    for inst in instances:
        d = inst.model_dump(mode="json")
        d["live_status"] = "running" if inst.container_name in running_names else "stopped"
        d["scrcpy_pids"] = scrcpy_pids.get(inst.adb_port, [])
        d["scrcpy_open"] = bool(d["scrcpy_pids"])
        items.append(d)
    return {"items": items, "total": len(items)}


@router.post("/create")
def create_device(req: DeviceCreateRequest):
    if not req.use_proxy:
        raise HTTPException(status_code=400, detail="Proxy is required for device creation (fail-closed).")
    mgr = RedroidManager()
    proxy = ProxyRepository.acquire_available_proxy(req.uid)
    if not proxy:
        raise HTTPException(status_code=503, detail=f"No available proxy in pool for UID {req.uid}.")

    inst = mgr.create_instance(
        account_uid=req.uid,
        proxy_url=proxy.url,
        use_proxy=True,
        existing_proxy=proxy,
    )
    AccountRepository.bind_container(req.uid, inst.container_id, inst.device_profile_id or "")

    apk_installed = False
    if req.install_apk:
        from src.redroid.apk_installer import get_default_fb_apk_path
        apk_path = Path(req.apk_path) if req.apk_path else get_default_fb_apk_path()
        if apk_path.exists():
            adb = ADBClient(port=inst.adb_port)
            if adb.connect():
                apk_installed = adb.install_apk(str(apk_path))
    return {"instance": inst.model_dump(mode="json"), "apk_installed": apk_installed}


@router.post("/install-apk")
def install_apk_batch(req: InstallApkRequest):
    from src.redroid.apk_installer import get_default_fb_apk_path
    apk_path = Path(req.apk_path) if req.apk_path else get_default_fb_apk_path()
    if not apk_path.exists():
        raise HTTPException(status_code=404, detail=f"APK file not found: {apk_path}")

    if req.all_accounts:
        targets = [inst.account_uid for inst in RedroidRepository.list_all() if inst.account_uid]
    else:
        targets = req.uids or []

    def _runner(run: ManagedRun):
        mgr = RedroidManager()
        completed = 0
        failed = 0

        def _install_one(uid: str):
            nonlocal completed, failed
            if run.cancel_event.is_set():
                return
            inst = RedroidRepository.get_by_account_uid(uid)
            if not inst:
                failed += 1
                return
            was_stopped = mgr.get_live_docker_status(inst.container_name) == "stopped"
            if was_stopped:
                mgr.start_instance(inst.container_name, use_proxy=False, offline_only=True)
            adb = ADBClient(port=inst.adb_port)
            ok = adb.connect() and adb.install_apk(str(apk_path))
            if ok:
                completed += 1
            else:
                failed += 1
            if was_stopped:
                mgr.stop_instance(inst.container_name)
            task_manager.update_progress(run.run_id, completed=completed, failed=failed)

        with ThreadPoolExecutor(max_workers=max(1, req.threads)) as pool:
            list(pool.map(_install_one, targets))
        return {"total": len(targets), "completed": completed, "failed": failed}

    run = task_manager.submit_run(
        run_type="install_apk",
        title=f"Install APK ({len(targets)} devices)",
        target_fn=_runner,
        total=len(targets),
    )
    return run.to_dict()


@router.post("/{target}/start")
def start_device(target: str, req: Optional[DeviceStartRequest] = None):
    req = req or DeviceStartRequest()
    if not req.use_proxy:
        raise HTTPException(status_code=400, detail="Proxy is required to start device (fail-closed).")
    inst = _resolve_instance(target)
    if not inst:
        raise HTTPException(status_code=404, detail=f"Device '{target}' not found")

    mgr = RedroidManager()
    proxy_url = req.proxy_url
    proxy = None
    if not proxy_url and inst.account_uid:
        proxy = ProxyRepository.acquire_available_proxy(inst.account_uid)
        if not proxy:
            raise HTTPException(status_code=503, detail=f"No available proxy in pool for UID {inst.account_uid}.")
        proxy_url = proxy.url

    mgr.start_instance(inst.container_name, proxy_url=proxy_url, use_proxy=True, existing_proxy=proxy)
    return {"started": True, "container_name": inst.container_name, "adb_port": inst.adb_port}


@router.post("/{target}/stop")
def stop_device(target: str):
    mgr = RedroidManager()
    scrcpy_mgr = ScrcpyManager()

    if target.lower() == "all":
        running = mgr.get_running_container_names()
        for inst in RedroidRepository.list_all():
            if inst.container_name in running:
                scrcpy_mgr.close_scrcpy(inst.adb_port)
                mgr.stop_instance(inst.container_name)
        released = ProxyRepository.release_all_proxies()
        return {"stopped": "all", "count": len(running), "released_proxies": released}

    inst = _resolve_instance(target)
    if not inst:
        raise HTTPException(status_code=404, detail=f"Device '{target}' not found")
    scrcpy_mgr.close_scrcpy(inst.adb_port)
    mgr.stop_instance(inst.container_name)
    if inst.account_uid:
        for p in ProxyRepository.list_all(status="working"):
            if p.assigned_account_uid == inst.account_uid and p.id is not None:
                ProxyRepository.release_proxy_by_id(p.id)
    return {"stopped": True, "container_name": inst.container_name}


@router.post("/{port}/scrcpy")
def control_scrcpy(port: int, req: ScrcpyActionRequest):
    scrcpy_mgr = ScrcpyManager()
    act = req.action.lower().strip()
    if act == "open":
        inst = _resolve_instance(str(port))
        title = f"Redroid [UID: {inst.account_uid or 'Unknown'}] (Port: {port})" if inst else f"Redroid (Port: {port})"
        ok = scrcpy_mgr.open_scrcpy(adb_port=port, window_title=title)
        if ok and req.open_fb:
            try:
                adb = ADBClient(port=port)
                if adb.connect():
                    adb.launch_app(FB_KATANA_PACKAGE)
            except Exception:
                pass
        return {"ok": ok, "action": act, "port": port}
    if act == "close":
        killed = scrcpy_mgr.close_scrcpy(port)
        return {"ok": True, "action": act, "port": port, "killed": killed}
    if act == "tile_all":
        res = scrcpy_mgr.sync_auto_scrcpy()
        return {"ok": True, "action": act, "result": res}
    if act == "hide_keyboard":
        ok = scrcpy_mgr.hide_virtual_keyboard(port)
        return {"ok": ok, "action": act, "port": port}
    if act == "paste_text":
        ok = scrcpy_mgr.paste_to_device(port, text=req.text)
        return {"ok": ok, "action": act, "port": port}
    raise HTTPException(status_code=400, detail=f"Unsupported scrcpy action '{req.action}'")


@router.post("/{target}/dump")
def dump_device_view(target: str):
    inst = _resolve_instance(target)
    port = inst.adb_port if inst else (int(target) if str(target).isdigit() else None)
    if not port:
        raise HTTPException(status_code=404, detail=f"Device '{target}' not found")

    from datetime import datetime
    import uiautomator2 as u2
    from src.core.constants import get_adb_target

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dump_dir = DUMPS_DIR / ts
    dump_dir.mkdir(parents=True, exist_ok=True)
    img_path = dump_dir / "screenshot.png"
    xml_path = dump_dir / "dumped_view.xml"

    d = u2.connect(get_adb_target(port))
    d.screenshot(str(img_path))
    xml_content = d.dump_hierarchy(compressed=False)
    xml_path.write_text(xml_content, encoding="utf-8")

    return {
        "port": port,
        "timestamp": ts,
        "image_url": f"/media/dumps/{ts}/screenshot.png",
        "xml_path": xml_path.as_posix(),
    }

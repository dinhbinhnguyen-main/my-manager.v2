"""Proxies & System Settings endpoints."""

import os
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.ai.gemini_service import GeminiService
from src.core.models import Proxy, ProxyStatus
from src.db.repository import ProxyRepository, SettingRepository
from src.proxy.service import ProxyService

router = APIRouter(prefix="/api", tags=["proxies_settings"])


class ProxyCreateRequest(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    urls_text: Optional[str] = None


class SettingsUpdateRequest(BaseModel):
    settings: Dict[str, Any]


class AITestRequest(BaseModel):
    model: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    is_rental: bool = True


@router.get("/proxies")
def list_proxies(status: Optional[str] = Query(None)):
    items = ProxyRepository.list_all(status=status)
    return {"items": [p.model_dump(mode="json") for p in items], "total": len(items)}


@router.post("/proxies")
def create_proxies(req: ProxyCreateRequest):
    created: List[Dict[str, Any]] = []
    if req.urls_text:
        for idx, line in enumerate(req.urls_text.splitlines(), start=1):
            clean = ProxyService.normalize_rotation_url(line)
            if not clean or clean.startswith("#"):
                continue
            p = ProxyRepository.add(Proxy(name=f"{req.name or 'Proxy'}_{idx}", url=clean, status=ProxyStatus.AVAILABLE))
            created.append(p.model_dump(mode="json"))
        return {"created": len(created), "items": created}

    if req.url:
        clean_url = ProxyService.normalize_rotation_url(req.url)
        p = ProxyRepository.add(Proxy(name=req.name or "Proxy", url=clean_url, status=ProxyStatus.AVAILABLE))
        return {"created": 1, "items": [p.model_dump(mode="json")]}

    raise HTTPException(status_code=400, detail="Provide 'url' or 'urls_text'")


@router.delete("/proxies/{proxy_id}")
def delete_proxy(proxy_id: str):
    ok = ProxyRepository.delete(proxy_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Proxy '{proxy_id}' not found")
    return {"deleted": True, "target": proxy_id}


@router.post("/proxies/release-stale")
def release_stale_proxies(all_proxies: bool = Query(False)):
    if all_proxies:
        released = ProxyRepository.release_all_proxies()
    else:
        released = ProxyRepository.release_stale_proxies()
    return {"released": released, "all_proxies": all_proxies}


@router.post("/proxies/{proxy_id}/test-rotate")
def test_rotate_proxy(proxy_id: str):
    target = None
    for p in ProxyRepository.list_all():
        if str(p.id) == str(proxy_id) or p.name == proxy_id:
            target = p
            break
    if not target:
        raise HTTPException(status_code=404, detail=f"Proxy '{proxy_id}' not found")

    ok, parsed, msg, cooldown = ProxyService.rotate_proxy_api(target.url)
    return {
        "ok": ok,
        "proxy_id": target.id,
        "name": target.name,
        "parsed": parsed,
        "message": msg,
        "cooldown_seconds": cooldown,
    }


@router.get("/settings")
def get_settings():
    rows = SettingRepository.list_all()
    mapping = {r["name"]: r["value"] for r in rows}
    return {"settings": mapping, "items": rows}


@router.put("/settings")
def update_settings(req: SettingsUpdateRequest):
    for k, v in req.settings.items():
        val_str = "" if v is None else str(v)
        SettingRepository.set(k, val_str)
        if k == "redroid_adb_host" and val_str:
            os.environ["REDROID_ADB_HOST"] = val_str
    return {"updated": list(req.settings.keys())}


@router.get("/ai/models")
def list_ai_models(refresh: bool = Query(False)):
    gemini = GeminiService()
    catalog = gemini.get_models_catalog(force_refresh=refresh)
    return {
        "items": catalog["items"],
        "source": catalog["source"],
        "error": catalog["error"],
        "current": {
            "gemini_model": gemini.get_primary_model(),
            "gemini_vision_model": gemini.get_vision_model(),
            "gemini_fallback_model": gemini.get_fallback_model(),
        },
    }


@router.post("/ai/test")
def test_ai_generation(req: Optional[AITestRequest] = None):
    gemini = GeminiService()
    payload = req or AITestRequest()
    return gemini.test_connection(
        model_override=payload.model,
        title=payload.title,
        description=payload.description,
        is_rental=payload.is_rental,
    )

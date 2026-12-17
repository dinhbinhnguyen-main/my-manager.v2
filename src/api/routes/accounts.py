"""Accounts CRUD, bulk import, bulk group transfer, and 2FA TOTP endpoints."""

import time
from typing import List, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.core.models import Account, AccountStatus
from src.db.repository import AccountRepository, RedroidRepository, ProxyRepository
from src.redroid.manager import RedroidManager
from src.utils.totp import get_totp

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


class AccountCreateRequest(BaseModel):
    uid: str
    password: str = ""
    username: Optional[str] = None
    two_fa: Optional[str] = None
    email: Optional[str] = None
    email_password: Optional[str] = None
    status: AccountStatus = AccountStatus.IDLE
    group_id: int = 0
    rotation_day: Optional[int] = None
    note: Optional[str] = None
    category: str = "real_estate"
    transaction_type: str = "rental"


class AccountUpdateRequest(BaseModel):
    password: Optional[str] = None
    username: Optional[str] = None
    two_fa: Optional[str] = None
    email: Optional[str] = None
    email_password: Optional[str] = None
    status: Optional[AccountStatus] = None
    group_id: Optional[int] = None
    rotation_day: Optional[int] = None
    note: Optional[str] = None
    category: Optional[str] = None
    transaction_type: Optional[str] = None


class BulkImportRequest(BaseModel):
    raw_text: str
    group_id: int = 0
    category: str = "real_estate"
    transaction_type: str = "rental"
    status: AccountStatus = AccountStatus.IDLE


class BulkGroupRequest(BaseModel):
    target_group_id: int
    uids: Optional[List[str]] = None
    from_group_id: Optional[int] = None
    limit: Optional[int] = None


@router.get("")
def list_accounts(
    q: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    group_id: Optional[int] = Query(None),
    category: Optional[str] = Query(None),
    transaction_type: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
):
    res = AccountRepository.search_paginated(
        q=q,
        status=status,
        group_id=group_id,
        category=category,
        transaction_type=transaction_type,
        page=page,
        page_size=page_size,
    )
    return {
        "items": [a.model_dump(mode="json") for a in res["items"]],
        "total": res["total"],
        "page": res["page"],
        "page_size": res["page_size"],
    }


@router.post("")
def create_account(req: AccountCreateRequest):
    acc = Account(**req.model_dump())
    saved = AccountRepository.add(acc)
    return saved.model_dump(mode="json")


@router.put("/{uid}")
def update_account(uid: str, req: AccountUpdateRequest):
    existing = AccountRepository.get_by_uid(uid)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Account {uid} not found")
    data = existing.model_dump()
    nullable_fields = {"username", "two_fa", "email", "email_password", "note"}
    for k, v in req.model_dump(exclude_unset=True).items():
        if v is not None or k in nullable_fields:
            data[k] = v
    AccountRepository.add(Account(**data))
    refreshed = AccountRepository.get_by_uid(uid)
    return (refreshed or Account(**data)).model_dump(mode="json")


@router.delete("/{uid}")
def delete_account(uid: str, purge_container: bool = Query(True)):
    existing = AccountRepository.get_by_uid(uid)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Account {uid} not found")

    if purge_container:
        inst = RedroidRepository.get_by_account_uid(uid)
        if inst:
            try:
                RedroidManager().remove_instance(inst.container_name)
            except Exception:
                pass
        for p in ProxyRepository.list_all(status="working"):
            if p.assigned_account_uid == uid and p.id is not None:
                ProxyRepository.release_proxy_by_id(p.id)

    AccountRepository.delete(uid)
    return {"deleted": True, "uid": uid}


@router.post("/bulk-import")
def bulk_import_accounts(req: BulkImportRequest):
    return AccountRepository.bulk_import(
        raw_text=req.raw_text,
        group_id=req.group_id,
        category=req.category,
        transaction_type=req.transaction_type,
        status=req.status,
    )


@router.post("/bulk-group")
def bulk_group_accounts(req: BulkGroupRequest):
    updated = AccountRepository.update_group_id(
        target_group_id=req.target_group_id,
        uids=req.uids,
        from_group_id=req.from_group_id,
        limit=req.limit,
    )
    return {"updated": updated, "target_group_id": req.target_group_id}


@router.get("/{uid}/totp")
def get_account_totp(uid: str):
    acc = AccountRepository.get_by_uid(uid)
    if not acc:
        raise HTTPException(status_code=404, detail=f"Account {uid} not found")
    if not acc.two_fa:
        raise HTTPException(status_code=400, detail=f"Account {uid} has no 2FA secret")
    try:
        code = get_totp(acc.two_fa)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid 2FA secret: {e}")
    remaining = 30 - (int(time.time()) % 30)
    return {"uid": uid, "code": code, "remaining_seconds": remaining}

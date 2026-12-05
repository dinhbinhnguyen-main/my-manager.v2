"""CRM Products & Gemini AI Preview endpoints."""

from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.products import CRMProductService
from src.ai.gemini_service import GeminiService

router = APIRouter(prefix="/api/products", tags=["products"])


class AIPreviewRequest(BaseModel):
    transaction_type: Optional[str] = None
    custom_note: Optional[str] = None


@router.post("/sync")
def sync_crm_products(force: bool = Query(True)):
    bridge = CRMProductService()
    ok = bridge.sync_crm_database(force=force)
    return {"synced": ok, "db_path": bridge._crm_db_path.as_posix()}


@router.get("")
def list_products(
    q: Optional[str] = Query(None),
    transaction_type: Optional[str] = Query(None),
    property_type: Optional[str] = Query(None),
    ward: Optional[str] = Query(None),
    min_price: Optional[float] = Query(None),
    max_price: Optional[float] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=200),
):
    bridge = CRMProductService()
    return bridge.list_crm_properties(
        q=q,
        transaction_type=transaction_type,
        property_type=property_type,
        ward=ward,
        min_price=min_price,
        max_price=max_price,
        page=page,
        page_size=page_size,
    )


@router.post("/{property_id}/ai-preview")
def ai_preview_product(property_id: str, req: Optional[AIPreviewRequest] = None):
    bridge = CRMProductService()
    prop = bridge.get_crm_property_by_id(property_id)
    if not prop:
        raise HTTPException(status_code=404, detail=f"Property '{property_id}' not found")

    gemini = GeminiService()
    if not gemini.get_api_key():
        raise HTTPException(status_code=400, detail="Gemini API key is not configured in settings")

    title, raw_desc = bridge.format_product_summary(prop)
    trans = (req.transaction_type if req and req.transaction_type else prop.get("transaction_type")) or "sale"
    is_rental = str(trans).lower() in ("rental", "rent", "thue", "cho_thue", "1")
    rewritten_title, rewritten_body = gemini.rewrite_real_estate_listing(
        raw_title=title,
        raw_description=raw_desc,
        is_rental=is_rental,
        product_info=prop,
    )
    return {
        "property_id": property_id,
        "original_title": title,
        "rewritten_title": rewritten_title,
        "rewritten_body": rewritten_body,
    }

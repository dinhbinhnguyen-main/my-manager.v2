"""CRM Product Service syncing snapshots from crm_server_url to local SQLite and image cache."""

import json
import logging
import os
import random
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import requests

from src.core.constants import CRM_DB_PATH, CRM_IMAGES_DIR, CRM_SERVER_URL
from src.db.repository import DeviceProfileRepository, PostHistoryRepository, SettingRepository
from src.products.formatter import (
    CRM_ACCESS_TYPE_MAP,
    CRM_FURNITURE_MAP,
    CRM_PROPERTY_TYPE_MAP,
    format_district,
    format_product_summary,
    format_province,
    format_ward,
    normalize_transaction_type,
)
from src.products.watermark import apply_watermark_to_image

logger = logging.getLogger(__name__)


class CRMProductService:
    """Queries real estate products and images synced from the CRM Server."""

    def __init__(self) -> None:
        self._crm_url = SettingRepository.get("crm_server_url", CRM_SERVER_URL) or CRM_SERVER_URL
        self._crm_db_path = Path(SettingRepository.get("crm_db_path", str(CRM_DB_PATH)))
        self._crm_images_dir = Path(SettingRepository.get("crm_images_dir", str(CRM_IMAGES_DIR)))
        self._crm_images_dir.mkdir(parents=True, exist_ok=True)

    def sync_crm_database(self, force: bool = False, max_age_seconds: int = 1800) -> bool:
        """Downloads SQLite snapshot from CRM (GET /api/crm/sync-db) with local cache fallback."""
        db_path = self._crm_db_path
        if not force and db_path.exists() and db_path.stat().st_size > 0:
            try:
                if time.time() - db_path.stat().st_mtime < max_age_seconds:
                    return True
            except Exception:
                pass

        sync_url = f"{self._crm_url.rstrip('/')}/api/crm/sync-db"
        logger.info(f"Syncing CRM database from {sync_url}...")
        try:
            resp = requests.get(sync_url, timeout=10.0)
            if resp.status_code == 200 and len(resp.content) > 1000:
                db_path.parent.mkdir(parents=True, exist_ok=True)
                temp_path = db_path.with_suffix(".tmp")
                with open(temp_path, "wb") as f:
                    f.write(resp.content)
                temp_path.replace(db_path)
                logger.info(f"Successfully synced CRM DB ({len(resp.content):,} bytes) to {db_path}")
                return True
            logger.warning(f"CRM sync-db returned unexpected HTTP status {resp.status_code}")
        except Exception as e:
            if db_path.exists() and db_path.stat().st_size > 0:
                logger.warning(f"Could not reach CRM server {sync_url} ({e}). Using local cached snapshot.")
                return True
            logger.error(f"Failed to sync CRM database from {sync_url}: {e}")
            return False

        return db_path.exists()

    def _open_crm_db(self) -> Optional[sqlite3.Connection]:
        if not self._crm_db_path.exists():
            return None
        conn = sqlite3.connect(str(self._crm_db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _format_crm_property_row(self, r: Dict[str, Any]) -> Dict[str, Any]:
        prop_type = str(r.get("propertyType") or "TOWNHOUSE").upper()
        raw_cat = CRM_PROPERTY_TYPE_MAP.get(prop_type, "Nhà phố")
        price_vnd = r.get("priceVnd") or 0
        area = r.get("landAreaM2") or 0

        images_list: List[str] = []
        raw_images = r.get("images")
        if raw_images:
            try:
                images_list = json.loads(raw_images)
            except Exception:
                pass
        thumb = r.get("thumbnailUrl")
        if thumb and thumb not in images_list:
            images_list.insert(0, thumb)

        return {
            "id": str(r.get("id")),
            "pid": r.get("productCode") or str(r.get("id")),
            "product_code": r.get("productCode"),
            "title": r.get("title") or f"{raw_cat} {r.get('fullAddress') or ''}",
            "category": prop_type.lower(),
            "property_type": prop_type,
            "transaction_type": normalize_transaction_type(r.get("transactionType")),
            "price": price_vnd,
            "price_vnd": price_vnd,
            "unit": "VND",
            "area": area,
            "floor_area": r.get("floorAreaM2"),
            "floors": r.get("floors") or 1,
            "structure": r.get("floors") or 1,
            "bedrooms": r.get("totalBedrooms") or 0,
            "bathrooms": r.get("bathrooms") or 1,
            "function": f"{r.get('totalBedrooms', 0)} PN, {r.get('bathrooms', 1)} WC" if r.get("totalBedrooms") else "",
            "street": r.get("street") or "",
            "ward": format_ward(r.get("ward") or ""),
            "district": format_district(r.get("city") or "Đà Lạt"),
            "city": r.get("city") or "Đà Lạt",
            "province": format_province(r.get("province") or "Lâm Đồng"),
            "full_address": r.get("fullAddress") or "",
            "legal": r.get("legalNotes") or r.get("ownershipForm") or "",
            "building_line": CRM_ACCESS_TYPE_MAP.get(str(r.get("accessType") or "").upper(), ""),
            "furniture": CRM_FURNITURE_MAP.get(str(r.get("furnitureStatus") or "").upper(), ""),
            "description": r.get("description") or "",
            "images": images_list,
            "thumbnail_url": thumb,
            "source": "crm",
        }

    def _select_smart_property_row(
        self,
        rows: List[Dict[str, Any]],
        account_uid: Optional[str] = None,
        target_group: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Filters out recently posted properties for `account_uid` / `target_group` (with safe relaxation)
        and optionally prioritizes properties with the fewest posts in the last 7 days.
        """
        if not rows:
            return None

        try:
            acc_days = int(SettingRepository.get("dedup_same_property_per_account_days", "14") or 14)
        except Exception:
            acc_days = 14
        try:
            grp_days = int(SettingRepository.get("dedup_same_property_in_group_days", "7") or 7)
        except Exception:
            grp_days = 7
        prioritize_raw = SettingRepository.get("prioritize_least_posted_properties", "true")
        prioritize_least = str(prioritize_raw).strip().lower() not in ("false", "0", "no", "off")

        acc_excluded: set[str] = set()
        grp_excluded: set[str] = set()
        try:
            if account_uid and acc_days > 0:
                acc_excluded = PostHistoryRepository.get_recent_property_ids_for_account(account_uid, days=acc_days)
            if target_group and grp_days > 0:
                grp_excluded = PostHistoryRepository.get_recent_property_ids_for_group(target_group, days=grp_days)
        except Exception as e:
            logger.debug(f"PostHistory lookup skipped: {e}")

        def _not_in(row_list: List[Dict[str, Any]], excluded: set[str]) -> List[Dict[str, Any]]:
            if not excluded:
                return row_list
            return [
                r for r in row_list
                if str(r.get("id")) not in excluded and str(r.get("productCode") or "") not in excluded
            ]

        candidates = _not_in(rows, acc_excluded | grp_excluded)
        if not candidates and grp_excluded:
            candidates = _not_in(rows, grp_excluded)
        if not candidates and acc_excluded:
            candidates = _not_in(rows, acc_excluded)
        if not candidates:
            candidates = rows

        if prioritize_least and len(candidates) > 1:
            try:
                counts = PostHistoryRepository.get_property_post_counts(days=7)
                if counts:
                    scored = [
                        (counts.get(str(r.get("id")), counts.get(str(r.get("productCode") or ""), 0)), r)
                        for r in candidates
                    ]
                    min_count = min(c for c, _ in scored)
                    least_pool = [r for c, r in scored if c == min_count]
                    if least_pool:
                        return random.choice(least_pool)
            except Exception as e:
                logger.debug(f"Least-posted scoring skipped: {e}")

        return random.choice(candidates)

    def get_random_crm_property(
        self,
        transaction_type: str = "rental",
        allow_fallback: bool = True,
        account_uid: Optional[str] = None,
        target_group: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        self.sync_crm_database()
        conn = self._open_crm_db()
        if not conn:
            return None

        trans_norm = normalize_transaction_type(transaction_type)
        if trans_norm == "rental":
            target_types = ("RENT", "RENTAL")
        elif trans_norm == "transfer":
            target_types = ("TRANSFER", "SANG_NHUONG")
        else:
            target_types = ("SALE", "BAN")

        try:
            cursor = conn.cursor()
            placeholders = ",".join("?" for _ in target_types)
            cursor.execute(
                f"""
                SELECT * FROM Property
                WHERE status = 'SELLING'
                  AND approvalStatus = 'APPROVED'
                  AND UPPER(transactionType) IN ({placeholders})
                """,
                target_types,
            )
            rows = [dict(r) for r in cursor.fetchall()]
            if not rows and allow_fallback:
                logger.warning(f"No CRM property matching {target_types}; falling back to any active selling property.")
                cursor.execute(
                    "SELECT * FROM Property WHERE status = 'SELLING' AND approvalStatus = 'APPROVED'"
                )
                rows = [dict(r) for r in cursor.fetchall()]

            chosen = self._select_smart_property_row(rows, account_uid=account_uid, target_group=target_group)
            return self._format_crm_property_row(chosen) if chosen else None
        except Exception as e:
            logger.error(f"Error querying CRM Property: {e}")
            return None
        finally:
            conn.close()

    def get_crm_property_by_id(self, property_id: Union[str, int]) -> Optional[Dict[str, Any]]:
        self.sync_crm_database()
        conn = self._open_crm_db()
        if not conn:
            logger.warning(f"CRM DB not found at {self._crm_db_path}")
            return None

        p_str = str(property_id).strip()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM Property WHERE id = ? OR productCode = ? OR LOWER(productCode) = ? LIMIT 1",
                (p_str, p_str, p_str.lower()),
            )
            row = cursor.fetchone()
            if row:
                res = self._format_crm_property_row(dict(row))
                logger.info(f"Retrieved CRM Property '{property_id}': [{res.get('pid')}] {res.get('title')}")
                return res
            logger.warning(f"CRM Property '{property_id}' not found.")
            return None
        except Exception as e:
            logger.error(f"Error querying CRM Property by ID '{property_id}': {e}")
            return None
        finally:
            conn.close()

    def list_crm_properties(
        self,
        q: Optional[str] = None,
        transaction_type: Optional[str] = None,
        property_type: Optional[str] = None,
        ward: Optional[str] = None,
        min_price: Optional[float] = None,
        max_price: Optional[float] = None,
        page: int = 1,
        page_size: int = 24,
    ) -> Dict[str, Any]:
        if not self._crm_db_path.exists():
            self.sync_crm_database()
        conn = self._open_crm_db()
        if not conn:
            return {"items": [], "total": 0, "page": page, "page_size": page_size}

        page = max(1, page)
        page_size = max(1, min(200, page_size))
        offset = (page - 1) * page_size

        where = "WHERE status = 'SELLING' AND approvalStatus = 'APPROVED'"
        params: List[Any] = []

        if q and q.strip():
            like = f"%{q.strip()}%"
            where += " AND (productCode LIKE ? OR title LIKE ? OR fullAddress LIKE ? OR street LIKE ?)"
            params.extend([like, like, like, like])

        if transaction_type and transaction_type.strip():
            trans_norm = normalize_transaction_type(transaction_type)
            if trans_norm == "rental":
                where += " AND UPPER(transactionType) IN ('RENT', 'RENTAL')"
            elif trans_norm == "transfer":
                where += " AND UPPER(transactionType) IN ('TRANSFER', 'SANG_NHUONG')"
            else:
                where += " AND UPPER(transactionType) IN ('SALE', 'BAN')"

        if property_type and property_type.strip():
            where += " AND UPPER(propertyType) = ?"
            params.append(property_type.strip().upper())

        if ward and ward.strip():
            where += " AND LOWER(ward) LIKE ?"
            params.append(f"%{ward.strip().lower()}%")

        if min_price is not None:
            where += " AND priceVnd >= ?"
            params.append(min_price)

        if max_price is not None:
            where += " AND priceVnd <= ?"
            params.append(max_price)

        try:
            cursor = conn.cursor()
            cursor.execute(f"SELECT COUNT(*) as cnt FROM Property {where}", tuple(params))
            total = int(cursor.fetchone()["cnt"])
            cursor.execute(
                f"SELECT * FROM Property {where} ORDER BY updatedAt DESC, id DESC LIMIT ? OFFSET ?",
                tuple(params + [page_size, offset]),
            )
            items = [self._format_crm_property_row(dict(row)) for row in cursor.fetchall()]
            return {"items": items, "total": total, "page": page, "page_size": page_size}
        except Exception as e:
            logger.error(f"Error listing CRM Properties: {e}")
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        finally:
            conn.close()

    def get_random_product_for_account(
        self, account: Any, allow_fallback: bool = True, target_group: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        trans_type = getattr(account, "transaction_type", "rental") or "rental"
        account_uid = getattr(account, "uid", None)
        return self.get_random_crm_property(
            transaction_type=trans_type,
            allow_fallback=allow_fallback,
            account_uid=account_uid,
            target_group=target_group,
        )

    def get_random_active_product(
        self, category: str = "real_estate", transaction_type: str = "rental", allow_fallback: bool = True
    ) -> Optional[Dict[str, Any]]:
        return self.get_random_crm_property(transaction_type=transaction_type, allow_fallback=allow_fallback)

    def get_random_active_real_estate(self, transaction_type: str = "rental") -> Optional[Dict[str, Any]]:
        return self.get_random_crm_property(transaction_type=transaction_type)

    def _prune_stale_session_watermarks(self, wm_dir: Path, max_age_seconds: int = 7200) -> None:
        """Removes temporary per-session watermark directories older than `max_age_seconds`."""
        if not wm_dir.exists():
            return
        cutoff = time.time() - max_age_seconds
        try:
            for entry in wm_dir.iterdir():
                if entry.is_dir() and entry.name.startswith("s_"):
                    try:
                        if entry.stat().st_mtime < cutoff:
                            shutil.rmtree(entry, ignore_errors=True)
                    except Exception:
                        pass
        except Exception:
            pass

    def get_product_images(
        self,
        product_id: str,
        is_watermark: bool = True,
        account_uid: Optional[str] = None,
        unique_session: Optional[bool] = None,
    ) -> List[str]:
        """Downloads and optionally watermarks images for a CRM Property ID or productCode."""
        self.sync_crm_database()
        conn = self._open_crm_db()
        if not conn:
            return []

        images_rel: List[str] = []
        code_label = str(product_id)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, productCode, thumbnailUrl, images FROM Property WHERE id = ? OR productCode = ? LIMIT 1",
                (str(product_id), str(product_id)),
            )
            row = cursor.fetchone()
            if not row:
                return []
            code_label = row["productCode"] or row["id"]
            if row["images"]:
                try:
                    images_rel = json.loads(row["images"])
                except Exception:
                    pass
            thumb = row["thumbnailUrl"]
            if thumb and thumb not in images_rel:
                images_rel.insert(0, thumb)
        except Exception as e:
            logger.error(f"Error querying CRM images for {product_id}: {e}")
            return []
        finally:
            conn.close()

        if not images_rel:
            return []

        local_crm_public = os.getenv("CRM_PUBLIC_DIR")
        local_files: List[str] = []

        for rel in images_rel:
            clean_rel = str(rel).strip().lstrip("/")
            if not clean_rel:
                continue

            if local_crm_public:
                cand_local = Path(local_crm_public) / clean_rel
                if cand_local.exists() and cand_local.is_file() and cand_local.stat().st_size > 0:
                    local_files.append(str(cand_local.resolve()))
                    continue

            cand_cache = self._crm_images_dir / clean_rel
            if cand_cache.exists() and cand_cache.is_file() and cand_cache.stat().st_size > 0:
                local_files.append(str(cand_cache.resolve()))
                continue

            img_url = f"{self._crm_url.rstrip('/')}/{clean_rel}"
            try:
                logger.info(f"Downloading product image from {img_url}...")
                resp = requests.get(img_url, timeout=10.0)
                if resp.status_code == 200 and len(resp.content) > 0:
                    cand_cache.parent.mkdir(parents=True, exist_ok=True)
                    with open(cand_cache, "wb") as f:
                        f.write(resp.content)
                    local_files.append(str(cand_cache.resolve()))
                else:
                    logger.warning(f"Failed to download image {img_url}: status {resp.status_code}")
            except Exception as e:
                logger.error(f"Error downloading image from {img_url}: {e}")

        if is_watermark and local_files:
            watermarked_files: List[str] = []
            safe_code = re.sub(r"[^\w\-_\.]", "_", str(code_label))
            wm_dir = self._crm_images_dir / "watermarked" / safe_code
            contact_name = SettingRepository.get("contact_name", "Đ. Bình")
            contact_phone = SettingRepository.get("contact_phone", "0375155525")

            if unique_session is None:
                pert_setting = SettingRepository.get("per_session_image_perturbation", "true")
                use_unique = str(pert_setting).strip().lower() not in ("false", "0", "no", "off")
            else:
                use_unique = bool(unique_session)

            device_profile = DeviceProfileRepository.get_by_account_uid(account_uid) if account_uid else None
            if use_unique:
                self._prune_stale_session_watermarks(wm_dir)
                uid_tag = re.sub(r"[^\w\-]", "", str(account_uid or "anon"))[:20] or "anon"
                session_dir = wm_dir / f"s_{uid_tag}_{uuid.uuid4().hex[:8]}"
            else:
                session_dir = wm_dir

            for src in local_files:
                dest_name = f"wm_{Path(src).stem}.jpg" if use_unique else f"wm_{Path(src).name}"
                dest_p = session_dir / dest_name
                if apply_watermark_to_image(
                    src,
                    str(dest_p),
                    contact_name=contact_name,
                    contact_phone=contact_phone,
                    unique_session=use_unique,
                    device_profile=device_profile,
                ):
                    watermarked_files.append(str(dest_p.resolve()))
                else:
                    watermarked_files.append(src)
            return watermarked_files

        return local_files

    def get_template(
        self, template_name: str = "description", transaction_type: str = "sale", category: str = "townhouse"
    ) -> Optional[str]:
        return None

    def format_product_summary(self, product: Dict[str, Any]) -> Tuple[str, str]:
        return format_product_summary(product)

"""Database repositories for Accounts, Proxies, Device Profiles, and Redroid Instances."""

import json
import logging
import threading
from typing import List, Optional, Union, Dict, Any, Set
from src.db.database import get_db_connection, get_db_cursor
from src.core.models import Account, Proxy, RedroidInstance, AutomationTask, AccountStatus, AutomationJob, JobStatus
from src.core.fingerprint import DeviceProfile

logger = logging.getLogger(__name__)


class AccountRepository:
    @staticmethod
    def add(account: Account) -> Account:
        norm_rot_day = int(account.rotation_day) % 7 if account.rotation_day is not None else None
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO accounts (uid, username, password, two_fa, email, email_password, status, group_id, rotation_day, note, category, transaction_type, proxy_id, container_id, device_profile_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    username=excluded.username,
                    password=excluded.password,
                    two_fa=excluded.two_fa,
                    email=excluded.email,
                    email_password=excluded.email_password,
                    status=excluded.status,
                    group_id=excluded.group_id,
                    rotation_day=COALESCE(excluded.rotation_day, accounts.rotation_day),
                    note=excluded.note,
                    category=excluded.category,
                    transaction_type=excluded.transaction_type,
                    updated_at=CURRENT_TIMESTAMP;
            """,
                (
                    account.uid,
                    account.username,
                    account.password,
                    account.two_fa,
                    account.email,
                    account.email_password,
                    account.status.value,
                    account.group_id,
                    norm_rot_day,
                    account.note,
                    account.category,
                    account.transaction_type,
                    account.proxy_id,
                    account.container_id,
                    account.device_profile_id,
                ),
            )
            cursor.execute("SELECT id, rotation_day FROM accounts WHERE uid = ?", (account.uid,))
            row = cursor.fetchone()
            if row:
                account.id = int(row["id"])
                if row["rotation_day"] is None:
                    computed_day = account.id % 7
                    cursor.execute(
                        "UPDATE accounts SET rotation_day = ? WHERE id = ?",
                        (computed_day, account.id),
                    )
                    account.rotation_day = computed_day
                else:
                    account.rotation_day = int(row["rotation_day"])
            else:
                account.id = cursor.lastrowid
            return account

    @staticmethod
    def set_rotation_day(uid: str, rotation_day: int) -> bool:
        """Sets explicit fixed rotation weekday (0=Monday .. 6=Sunday) for an account."""
        norm_day = int(rotation_day) % 7
        with get_db_cursor() as cursor:
            cursor.execute(
                "UPDATE accounts SET rotation_day = ?, updated_at = CURRENT_TIMESTAMP WHERE uid = ?",
                (norm_day, uid),
            )
            return cursor.rowcount > 0

    @staticmethod
    def get_by_uid(uid: str) -> Optional[Account]:
        with get_db_cursor() as cursor:
            cursor.execute("SELECT * FROM accounts WHERE uid = ?", (uid,))
            row = cursor.fetchone()
            if row:
                return Account(**dict(row))
            return None

    @staticmethod
    def get_by_username(username: str) -> Optional[Account]:
        with get_db_cursor() as cursor:
            cursor.execute("SELECT * FROM accounts WHERE username = ?", (username,))
            row = cursor.fetchone()
            if row:
                return Account(**dict(row))
            return None

    @staticmethod
    def list_all(
        status: Optional[str] = None, group_id: Optional[int] = None, limit: int = 100
    ) -> List[Account]:
        with get_db_cursor() as cursor:
            query = "SELECT * FROM accounts WHERE 1=1"
            params = []
            if status:
                query += " AND status = ?"
                params.append(status)
            if group_id is not None:
                query += " AND group_id = ?"
                params.append(group_id)
            query += " ORDER BY id DESC LIMIT ?"
            params.append(limit)

            cursor.execute(query, tuple(params))
            rows = cursor.fetchall()
            return [Account(**dict(row)) for row in rows]

    @staticmethod
    def list_by_group(group_id: int, status: Optional[str] = None, limit: int = 1000) -> List[Account]:
        return AccountRepository.list_all(status=status, group_id=group_id, limit=limit)

    @staticmethod
    def update_status(uid: str, status: AccountStatus, note: Optional[str] = None):
        with get_db_cursor() as cursor:
            if note:
                cursor.execute(
                    "UPDATE accounts SET status = ?, note = ?, updated_at = CURRENT_TIMESTAMP WHERE uid = ?",
                    (status.value, note, uid),
                )
            else:
                cursor.execute(
                    "UPDATE accounts SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE uid = ?",
                    (status.value, uid),
                )

    @staticmethod
    def bind_container(uid: str, container_id: str, device_profile_id: str):
        with get_db_cursor() as cursor:
            cursor.execute(
                "UPDATE accounts SET container_id = ?, device_profile_id = ?, updated_at = CURRENT_TIMESTAMP WHERE uid = ?",
                (container_id, device_profile_id, uid),
            )

    @staticmethod
    def unbind_container(uid: str):
        with get_db_cursor() as cursor:
            cursor.execute(
                "UPDATE accounts SET container_id = NULL, device_profile_id = NULL, updated_at = CURRENT_TIMESTAMP WHERE uid = ?",
                (uid,),
            )

    @staticmethod
    def get_by_id_or_uid(target: str) -> Optional[Account]:
        with get_db_cursor() as cursor:
            if str(target).isdigit():
                cursor.execute("SELECT * FROM accounts WHERE id = ? OR uid = ?", (int(target), str(target)))
            else:
                cursor.execute("SELECT * FROM accounts WHERE uid = ? OR username = ?", (target, target))
            row = cursor.fetchone()
            if row:
                return Account(**dict(row))
            return None

    @staticmethod
    def delete(target: str) -> bool:
        acc = AccountRepository.get_by_id_or_uid(target)
        if not acc:
            return False
        with get_db_cursor() as cursor:
            cursor.execute("DELETE FROM accounts WHERE uid = ?", (acc.uid,))
            cursor.execute("DELETE FROM automation_jobs WHERE account_uid = ?", (acc.uid,))
            cursor.execute("DELETE FROM automation_tasks WHERE account_uid = ?", (acc.uid,))
        return True
    @staticmethod
    def update_group_id(
        target_group_id: int,
        uids: Optional[List[str]] = None,
        from_group_id: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> int:
        """Quickly updates group_id for specific UIDs or transfers accounts between groups."""
        with get_db_cursor() as cursor:
            if uids:
                clean_uids = [u.strip() for u in uids if u.strip()]
                if not clean_uids:
                    return 0
                placeholders = ",".join("?" for _ in clean_uids)
                cursor.execute(
                    f"UPDATE accounts SET group_id = ?, updated_at = CURRENT_TIMESTAMP WHERE uid IN ({placeholders})",
                    (target_group_id, *clean_uids),
                )
                return cursor.rowcount
            elif from_group_id is not None:
                if limit and limit > 0:
                    cursor.execute(
                        f"""
                        UPDATE accounts SET group_id = ?, updated_at = CURRENT_TIMESTAMP 
                        WHERE uid IN (SELECT uid FROM accounts WHERE group_id = ? ORDER BY id ASC LIMIT ?)
                        """,
                        (target_group_id, from_group_id, limit),
                    )
                else:
                    cursor.execute(
                        "UPDATE accounts SET group_id = ?, updated_at = CURRENT_TIMESTAMP WHERE group_id = ?",
                        (target_group_id, from_group_id),
                    )
                return cursor.rowcount
            else:
                cursor.execute("UPDATE accounts SET group_id = ?, updated_at = CURRENT_TIMESTAMP", (target_group_id,))
                return cursor.rowcount

    @staticmethod
    def search_paginated(
        q: Optional[str] = None,
        status: Optional[str] = None,
        group_id: Optional[int] = None,
        category: Optional[str] = None,
        transaction_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 50,
    ) -> Dict[str, Any]:
        """Searches, filters, and paginates accounts."""
        page = max(1, page)
        page_size = max(1, min(500, page_size))
        offset = (page - 1) * page_size

        where = "WHERE 1=1"
        params: List[Any] = []
        if q and q.strip():
            like = f"%{q.strip()}%"
            where += " AND (uid LIKE ? OR username LIKE ? OR note LIKE ? OR email LIKE ?)"
            params.extend([like, like, like, like])
        if status and status.strip():
            where += " AND status = ?"
            params.append(status.strip())
        if group_id is not None:
            where += " AND group_id = ?"
            params.append(group_id)
        if category and category.strip():
            where += " AND category = ?"
            params.append(category.strip())
        if transaction_type and transaction_type.strip():
            where += " AND transaction_type = ?"
            params.append(transaction_type.strip())

        with get_db_cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) as cnt FROM accounts {where}", tuple(params))
            total = cursor.fetchone()["cnt"]

            cursor.execute(
                f"SELECT * FROM accounts {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                tuple(params + [page_size, offset]),
            )
            rows = cursor.fetchall()
            return {
                "items": [Account(**dict(row)) for row in rows],
                "total": total,
                "page": page,
                "page_size": page_size,
            }

    @staticmethod
    def count_by_status() -> Dict[str, int]:
        """Returns account counts grouped by status plus 'total'."""
        counts: Dict[str, int] = {s.value: 0 for s in AccountStatus}
        total = 0
        with get_db_cursor() as cursor:
            cursor.execute("SELECT status, COUNT(*) as cnt FROM accounts GROUP BY status")
            for row in cursor.fetchall():
                st = row["status"]
                cnt = int(row["cnt"])
                counts[st] = cnt
                total += cnt
        counts["total"] = total
        return counts

    @staticmethod
    def bulk_import(
        raw_text: str,
        group_id: int = 0,
        category: str = "real_estate",
        transaction_type: str = "rental",
        status: AccountStatus = AccountStatus.IDLE,
    ) -> Dict[str, Any]:
        """Imports accounts from newline-separated 'UID|PASS|2FA|EMAIL|EMAIL_PASS|NOTE' strings."""
        imported = 0
        skipped = 0
        errors: List[str] = []

        for idx, line in enumerate((raw_text or "").splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = [p.strip() for p in stripped.split("|")]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                skipped += 1
                errors.append(f"Line {idx}: expected at least UID|PASS")
                continue

            uid = parts[0]
            password = parts[1]
            two_fa = parts[2] if len(parts) > 2 and parts[2] else None
            email = parts[3] if len(parts) > 3 and parts[3] else None
            email_password = parts[4] if len(parts) > 4 and parts[4] else None
            note = parts[5] if len(parts) > 5 and parts[5] else None

            acc = Account(
                uid=uid,
                password=password,
                two_fa=two_fa,
                email=email,
                email_password=email_password,
                status=status,
                group_id=group_id,
                category=category,
                transaction_type=transaction_type,
                note=note,
            )
            AccountRepository.add(acc)
            imported += 1

        return {"imported": imported, "skipped": skipped, "errors": errors}


class DeviceProfileRepository:
    @staticmethod
    def add(profile: DeviceProfile):
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO device_profiles (
                    id, brand, manufacturer, model, product, device, board, hardware,
                    fingerprint, android_id, imei, mac_address, serial, width, height,
                    dpi, locale, timezone, sim_operator_name, sim_operator_numeric, sim_country_iso
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    brand=excluded.brand,
                    manufacturer=excluded.manufacturer,
                    model=excluded.model,
                    product=excluded.product,
                    device=excluded.device,
                    board=excluded.board,
                    hardware=excluded.hardware,
                    fingerprint=excluded.fingerprint,
                    android_id=excluded.android_id,
                    imei=excluded.imei,
                    mac_address=excluded.mac_address,
                    serial=excluded.serial,
                    width=excluded.width,
                    height=excluded.height,
                    dpi=excluded.dpi,
                    locale=excluded.locale,
                    timezone=excluded.timezone,
                    sim_operator_name=excluded.sim_operator_name,
                    sim_operator_numeric=excluded.sim_operator_numeric,
                    sim_country_iso=excluded.sim_country_iso;
            """,
                (
                    profile.id,
                    profile.brand,
                    profile.manufacturer,
                    profile.model,
                    profile.product,
                    profile.device,
                    profile.board,
                    profile.hardware,
                    profile.fingerprint,
                    profile.android_id,
                    profile.imei,
                    profile.mac_address,
                    profile.serial,
                    profile.width,
                    profile.height,
                    profile.dpi,
                    profile.locale,
                    profile.timezone,
                    profile.sim_operator_name,
                    profile.sim_operator_numeric,
                    profile.sim_country_iso,
                ),
            )

    @staticmethod
    def get_by_id(profile_id: str) -> Optional[DeviceProfile]:
        with get_db_cursor() as cursor:
            cursor.execute("SELECT * FROM device_profiles WHERE id = ?", (profile_id,))
            row = cursor.fetchone()
            if row:
                cleaned = {k: v for k, v in dict(row).items() if v is not None}
                return DeviceProfile(**cleaned)
            return None

    @staticmethod
    def delete(profile_id: str) -> bool:
        if not profile_id:
            return False
        with get_db_cursor() as cursor:
            cursor.execute("DELETE FROM device_profiles WHERE id = ?", (profile_id,))
            return cursor.rowcount > 0
    def list_all() -> List[DeviceProfile]:
        with get_db_cursor() as cursor:
            cursor.execute("SELECT * FROM device_profiles")
            results: List[DeviceProfile] = []
            for row in cursor.fetchall():
                cleaned = {k: v for k, v in dict(row).items() if v is not None}
                results.append(DeviceProfile(**cleaned))
            return results

    @staticmethod
    def get_by_account_uid(account_uid: str) -> Optional[DeviceProfile]:
        """Looks up the persisted DeviceProfile linked to an account UID (via accounts or redroid_instances)."""
        if not account_uid:
            return None
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                SELECT dp.* FROM device_profiles dp
                JOIN accounts a ON a.device_profile_id = dp.id
                WHERE a.uid = ?
                LIMIT 1
                """,
                (account_uid,),
            )
            row = cursor.fetchone()
            if not row:
                cursor.execute(
                    """
                    SELECT dp.* FROM device_profiles dp
                    JOIN redroid_instances r ON r.device_profile_id = dp.id
                    WHERE r.account_uid = ?
                    LIMIT 1
                    """,
                    (account_uid,),
                )
                row = cursor.fetchone()
            if row:
                cleaned = {k: v for k, v in dict(row).items() if v is not None}
                return DeviceProfile(**cleaned)
            return None

class ProxyRepository:
    @staticmethod
    def add(proxy: Proxy) -> Proxy:
        with get_db_cursor() as cursor:
            status_val = proxy.status.value if hasattr(proxy.status, 'value') else str(proxy.status)
            cursor.execute(
                """
                INSERT INTO proxies (name, url, status, current_proxy_http, assigned_account_uid)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    name=excluded.name,
                    status=excluded.status,
                    assigned_account_uid=COALESCE(excluded.assigned_account_uid, proxies.assigned_account_uid);
            """,
                (
                    proxy.name,
                    proxy.url,
                    status_val,
                    proxy.current_proxy_http,
                    proxy.assigned_account_uid,
                ),
            )
            cursor.execute("SELECT id FROM proxies WHERE url = ?", (proxy.url,))
            row = cursor.fetchone()
            if row:
                proxy.id = row["id"]
            return proxy

    _lock = threading.Lock()

    @staticmethod
    def acquire_available_proxy(account_uid: str) -> Optional[Proxy]:
        """Atomically locks an available Proxy URL for an account UID across threads and processes."""
        with ProxyRepository._lock:
            conn = get_db_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.cursor()

                # 1. Reuse existing non-unavailable proxy already bound to this account UID
                cursor.execute(
                    """
                    UPDATE proxies
                    SET status = 'working'
                    WHERE id = (
                        SELECT id FROM proxies
                        WHERE assigned_account_uid = ?
                          AND status != 'unavailable'
                        ORDER BY id ASC
                        LIMIT 1
                    )
                    RETURNING *;
                    """,
                    (account_uid,),
                )
                row = cursor.fetchone()
                if row:
                    conn.commit()
                    return Proxy(**dict(row))

                # 2. Otherwise atomically claim an 'available' proxy (prefer unassigned ones first)
                cursor.execute(
                    """
                    UPDATE proxies
                    SET status = 'working', assigned_account_uid = ?
                    WHERE id = (
                        SELECT id FROM proxies
                        WHERE status = 'available'
                        ORDER BY (assigned_account_uid IS NOT NULL AND assigned_account_uid != '') ASC, id ASC
                        LIMIT 1
                    )
                    RETURNING *;
                    """,
                    (account_uid,),
                )
                row = cursor.fetchone()
                conn.commit()
                return Proxy(**dict(row)) if row else None
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    @staticmethod
    def release_proxy_by_id(proxy_id: int):
        """Releases a specific proxy by ID back to available and unassigned."""
        with ProxyRepository._lock:
            with get_db_cursor() as cursor:
                cursor.execute(
                    "UPDATE proxies SET status = 'available', assigned_account_uid = NULL WHERE id = ?",
                    (proxy_id,),
                )

    @staticmethod
    def get_by_account_uid(account_uid: str) -> Optional[Proxy]:
        """Finds active proxy assigned to a specific account UID."""
        with ProxyRepository._lock:
            with get_db_cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM proxies WHERE assigned_account_uid = ? AND status != 'unavailable' LIMIT 1",
                    (account_uid,),
                )
                row = cursor.fetchone()
                return Proxy(**dict(row)) if row else None

    @staticmethod
    def release_proxy_by_account_uid(account_uid: str):
        """Releases all proxies currently bound to an account UID back to available."""
        with ProxyRepository._lock:
            with get_db_cursor() as cursor:
                cursor.execute(
                    "UPDATE proxies SET status = 'available', assigned_account_uid = NULL WHERE assigned_account_uid = ?",
                    (account_uid,),
                )

    @staticmethod
    def release_all_unassigned_proxies():
        """Resets all unassigned proxies back to 'available'."""
        with ProxyRepository._lock:
            with get_db_cursor() as cursor:
                cursor.execute(
                    "UPDATE proxies SET status = 'available' WHERE (assigned_account_uid IS NULL OR assigned_account_uid = '') AND status != 'unavailable'"
                )

    @staticmethod
    def release_stale_proxies():
        """
        Releases proxies that are marked 'working' or assigned to accounts
        that do not have an active running automation job in SQLite.
        """
        with ProxyRepository._lock:
            with get_db_cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE proxies 
                    SET status = 'available', assigned_account_uid = NULL 
                    WHERE status != 'unavailable' 
                      AND (
                        assigned_account_uid IS NULL 
                        OR assigned_account_uid = '' 
                        OR assigned_account_uid NOT IN (
                            SELECT account_uid FROM automation_jobs WHERE status = 'running'
                        )
                      )
                    """
                )

    @staticmethod
    def release_all_proxies():
        """Force-resets all proxies back to 'available' and unassigned."""
        with ProxyRepository._lock:
            with get_db_cursor() as cursor:
                cursor.execute(
                    "UPDATE proxies SET status = 'available', assigned_account_uid = NULL WHERE status != 'unavailable'"
                )

    @staticmethod
    def set_status(proxy_id_or_url: str, status: str):
        """Updates proxy status ('available', 'working', 'unavailable')."""
        clear_assignment = str(status).lower() == "available"
        with get_db_cursor() as cursor:
            if str(proxy_id_or_url).isdigit():
                if clear_assignment:
                    cursor.execute(
                        "UPDATE proxies SET status = ?, assigned_account_uid = NULL WHERE id = ?",
                        (status, int(proxy_id_or_url)),
                    )
                else:
                    cursor.execute(
                        "UPDATE proxies SET status = ? WHERE id = ?",
                        (status, int(proxy_id_or_url)),
                    )
            else:
                if clear_assignment:
                    cursor.execute(
                        "UPDATE proxies SET status = ?, assigned_account_uid = NULL WHERE url = ?",
                        (status, proxy_id_or_url),
                    )
                else:
                    cursor.execute(
                        "UPDATE proxies SET status = ? WHERE url = ?",
                        (status, proxy_id_or_url),
                    )

    @staticmethod
    def update_current_proxy_http(proxy_id_or_url: Union[int, str], current_proxy_http: str):
        """Stores the rotated IP:PORT string and updates timestamp."""
        with get_db_cursor() as cursor:
            if isinstance(proxy_id_or_url, int) or str(proxy_id_or_url).isdigit():
                cursor.execute(
                    "UPDATE proxies SET current_proxy_http = ?, last_rotated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (current_proxy_http, int(proxy_id_or_url)),
                )
            else:
                cursor.execute(
                    "UPDATE proxies SET current_proxy_http = ?, last_rotated_at = CURRENT_TIMESTAMP WHERE url = ?",
                    (current_proxy_http, str(proxy_id_or_url)),
                )

    @staticmethod
    def list_all(status: Optional[str] = None) -> List[Proxy]:
        with get_db_cursor() as cursor:
            if status:
                cursor.execute("SELECT * FROM proxies WHERE status = ? ORDER BY id ASC", (status,))
            else:
                cursor.execute("SELECT * FROM proxies ORDER BY id ASC")
            rows = cursor.fetchall()
            return [Proxy(**dict(row)) for row in rows]

    @staticmethod
    def delete(target: str) -> bool:
        with get_db_cursor() as cursor:
            if str(target).isdigit():
                cursor.execute("DELETE FROM proxies WHERE id = ?", (int(target),))
            else:
                cursor.execute("DELETE FROM proxies WHERE name = ? OR url = ?", (target, target))
            return cursor.rowcount > 0



class RedroidRepository:
    @staticmethod
    def add_or_update(instance: RedroidInstance):
        with get_db_cursor() as cursor:
            # Clean up any previous container records for this account_uid or container_name
            if instance.account_uid:
                cursor.execute(
                    "DELETE FROM redroid_instances WHERE (account_uid = ? OR container_name = ?) AND container_id != ?",
                    (instance.account_uid, instance.container_name, instance.container_id),
                )
            else:
                cursor.execute(
                    "DELETE FROM redroid_instances WHERE container_name = ? AND container_id != ?",
                    (instance.container_name, instance.container_id),
                )

            cursor.execute(
                """
                INSERT INTO redroid_instances (container_id, container_name, adb_port, scrcpy_port, status, account_uid, proxy_url, device_profile_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(container_id) DO UPDATE SET
                    container_name=excluded.container_name,
                    adb_port=excluded.adb_port,
                    scrcpy_port=excluded.scrcpy_port,
                    status=excluded.status,
                    account_uid=excluded.account_uid,
                    proxy_url=excluded.proxy_url,
                    device_profile_id=excluded.device_profile_id;
            """,
                (
                    instance.container_id,
                    instance.container_name,
                    instance.adb_port,
                    instance.scrcpy_port,
                    instance.status,
                    instance.account_uid,
                    instance.proxy_url,
                    instance.device_profile_id,
                ),
            )

    @staticmethod
    def get_by_account_uid(account_uid: str) -> Optional[RedroidInstance]:
        with get_db_cursor() as cursor:
            cursor.execute(
                "SELECT * FROM redroid_instances WHERE account_uid = ?", (account_uid,)
            )
            row = cursor.fetchone()
            if row:
                return RedroidInstance(**dict(row))
            return None

    @staticmethod
    def list_all() -> List[RedroidInstance]:
        with get_db_cursor() as cursor:
            cursor.execute("SELECT * FROM redroid_instances ORDER BY created_at DESC")
            rows = cursor.fetchall()
            return [RedroidInstance(**dict(row)) for row in rows]

    @staticmethod
    def update_status(container_name_or_id: str, status: str):
        with get_db_cursor() as cursor:
            cursor.execute(
                "UPDATE redroid_instances SET status = ? WHERE container_id = ? OR container_name = ? OR account_uid = ?",
                (status, container_name_or_id, container_name_or_id, container_name_or_id),
            )

    @staticmethod
    def get_by_identifier(target: str) -> Optional[RedroidInstance]:
        with get_db_cursor() as cursor:
            cursor.execute(
                "SELECT * FROM redroid_instances WHERE container_id = ? OR container_name = ? OR account_uid = ? OR adb_port = ?",
                (target, target, target, target),
            )
            row = cursor.fetchone()
            if row:
                return RedroidInstance(**dict(row))
            return None

    @staticmethod
    def delete_by_container(container_name_or_id: str):
        with get_db_cursor() as cursor:
            cursor.execute(
                "DELETE FROM redroid_instances WHERE container_id = ? OR container_name = ? OR account_uid = ?",
                (container_name_or_id, container_name_or_id, container_name_or_id),
            )


class SettingRepository:
    @staticmethod
    def get(name: str, default: str = "") -> str:
        """Retrieves a setting value by name."""
        with get_db_cursor() as cursor:
            cursor.execute("SELECT value FROM settings WHERE name = ?", (name,))
            row = cursor.fetchone()
            if row and row["value"] is not None:
                return row["value"]
            return default

    @staticmethod
    def set(name: str, value: str):
        """Sets or updates a setting value."""
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO settings (name, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(name) DO UPDATE SET
                    value=excluded.value,
                    updated_at=CURRENT_TIMESTAMP;
            """,
                (name, value),
            )

    @staticmethod
    def list_all() -> List[dict]:
        """Lists all system settings."""
        with get_db_cursor() as cursor:
            cursor.execute("SELECT name, value, updated_at FROM settings ORDER BY id ASC")
            rows = cursor.fetchall()
            return [dict(row) for row in rows]


class AutomationJobRepository:
    @staticmethod
    def create(job: AutomationJob) -> AutomationJob:
        with get_db_cursor() as cursor:
            status_val = job.status.value if hasattr(job.status, 'value') else str(job.status)
            cursor.execute(
                """
                INSERT INTO automation_jobs (name, group_tag, account_uid, actions_json, current_step_index, current_action, status, container_id, result_message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.name,
                    job.group_tag,
                    job.account_uid,
                    job.actions_json,
                    job.current_step_index,
                    job.current_action,
                    status_val,
                    job.container_id,
                    job.result_message,
                ),
            )
            job.id = cursor.lastrowid
            return job

    @staticmethod
    def get_by_id(job_id: int) -> Optional[AutomationJob]:
        with get_db_cursor() as cursor:
            cursor.execute("SELECT * FROM automation_jobs WHERE id = ?", (job_id,))
            row = cursor.fetchone()
            if row:
                return AutomationJob(**dict(row))
            return None

    @staticmethod
    def list_jobs(group_tag: Optional[str] = None, status: Optional[str] = None) -> List[AutomationJob]:
        with get_db_cursor() as cursor:
            query = "SELECT * FROM automation_jobs"
            params = []
            conditions = []
            if group_tag:
                conditions.append("group_tag = ?")
                params.append(group_tag)
            if status:
                conditions.append("status = ?")
                params.append(status)
            if conditions:
                query += " WHERE " + " AND ".join(conditions)
            query += " ORDER BY id ASC"
            cursor.execute(query, params)
            rows = cursor.fetchall()
            return [AutomationJob(**dict(row)) for row in rows]

    @staticmethod
    def update_status(job_id: int, status: str, result_message: Optional[str] = None, current_step_index: Optional[int] = None, current_action: Optional[str] = None, container_id: Optional[str] = None):
        with get_db_cursor() as cursor:
            updates = ["status = ?"]
            params = [status]
            if result_message is not None:
                updates.append("result_message = ?")
                params.append(result_message)
            if current_step_index is not None:
                updates.append("current_step_index = ?")
                params.append(current_step_index)
            if current_action is not None:
                updates.append("current_action = ?")
                params.append(current_action)
            if container_id is not None:
                updates.append("container_id = ?")
                params.append(container_id)
            if status == "running":
                updates.append("started_at = CURRENT_TIMESTAMP")
            elif status in ("finished", "failed"):
                updates.append("finished_at = CURRENT_TIMESTAMP")

            params.append(job_id)
            sql = f"UPDATE automation_jobs SET {', '.join(updates)} WHERE id = ?"
            cursor.execute(sql, params)

    @staticmethod
    def delete(target: Optional[str] = None, group_tag: Optional[str] = None, status: Optional[str] = None) -> int:
        with get_db_cursor() as cursor:
            query = "DELETE FROM automation_jobs WHERE 1=1"
            params = []
            if target:
                if str(target).isdigit():
                    query += " AND (id = ? OR group_tag = ? OR account_uid = ?)"
                    params.extend([int(target), target, target])
                else:
                    query += " AND (group_tag = ? OR account_uid = ?)"
                    params.extend([target, target])
            if group_tag:
                query += " AND group_tag = ?"
                params.append(group_tag)
            if status:
                query += " AND status = ?"
                params.append(status)

            cursor.execute(query, tuple(params))
            return cursor.rowcount

    @staticmethod
    def reset(group_tag: Optional[str] = None, target: Optional[str] = None, status_filter: Optional[str] = None) -> int:
        with get_db_cursor() as cursor:
            query = """
                UPDATE automation_jobs 
                SET status = 'pending',
                    current_step_index = 0,
                    current_action = NULL,
                    container_id = NULL,
                    result_message = NULL,
                    started_at = NULL,
                    finished_at = NULL
                WHERE 1=1
            """
            params = []
            if group_tag and group_tag.lower() != "all":
                query += " AND group_tag = ?"
                params.append(group_tag)
            if target and str(target).lower() != "all":
                if str(target).isdigit():
                    query += " AND (id = ? OR group_tag = ? OR account_uid = ?)"
                    params.extend([int(target), target, target])
                else:
                    query += " AND (group_tag = ? OR account_uid = ?)"
                    params.extend([target, target])
            if status_filter:
                query += " AND status = ?"
                params.append(status_filter)

            cursor.execute(query, tuple(params))
            count = cursor.rowcount

        # Clean up stale/leaked proxies when jobs are reset
        ProxyRepository.release_stale_proxies()
        return count


def recover_orphan_resources(
    active_uids: Optional[Set[str]] = None,
    check_live_containers: bool = False,
) -> Dict[str, int]:
    """
    Marks orphan 'running' automation_jobs as 'failed' and releases orphan 'working' proxies
    back to 'available', preserving any UIDs currently executing in-process or in live containers.
    """
    # Fast path: skip Docker/task inspection if there are no running jobs or working proxies in SQLite
    with get_db_cursor() as cursor:
        cursor.execute(
            """
            SELECT 1 FROM automation_jobs WHERE status = 'running'
            UNION ALL
            SELECT 1 FROM proxies WHERE status = 'working'
            LIMIT 1
            """
        )
        if cursor.fetchone() is None:
            return {"jobs_recovered": 0, "proxies_released": 0}

    protected_uids: Set[str] = {str(u).strip() for u in (active_uids or set()) if str(u).strip()}

    try:
        from src.automation.task_manager import task_manager

        for run in task_manager.list_runs():
            if run.get("status") in ("pending", "running", "cancelling"):
                for u in (run.get("progress") or {}).get("active_uids") or []:
                    if str(u).strip():
                        protected_uids.add(str(u).strip())
    except Exception:
        pass

    if check_live_containers:
        try:
            from src.core.constants import DEFAULT_CONTAINER_PREFIX
            from src.redroid.manager import RedroidManager

            for c_name in RedroidManager().get_running_container_names():
                if c_name.startswith(DEFAULT_CONTAINER_PREFIX):
                    protected_uids.add(c_name[len(DEFAULT_CONTAINER_PREFIX):])
        except Exception:
            pass

    jobs_recovered = 0
    proxies_released = 0
    with ProxyRepository._lock:
        conn = get_db_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()

            if protected_uids:
                placeholders = ",".join("?" for _ in protected_uids)
                params = tuple(protected_uids)
                cursor.execute(
                    f"""
                    UPDATE automation_jobs
                    SET status = 'failed',
                        result_message = 'Interrupted by process restart',
                        finished_at = CURRENT_TIMESTAMP
                    WHERE status = 'running'
                      AND (account_uid IS NULL OR account_uid NOT IN ({placeholders}))
                    """,
                    params,
                )
                jobs_recovered = cursor.rowcount

                cursor.execute(
                    f"""
                    UPDATE proxies
                    SET status = 'available', assigned_account_uid = NULL
                    WHERE status = 'working'
                      AND (
                        assigned_account_uid IS NULL
                        OR assigned_account_uid = ''
                        OR (
                            assigned_account_uid NOT IN ({placeholders})
                            AND assigned_account_uid NOT IN (
                                SELECT account_uid FROM automation_jobs WHERE status = 'running'
                            )
                        )
                      )
                    """,
                    params,
                )
                proxies_released = cursor.rowcount
            else:
                cursor.execute(
                    """
                    UPDATE automation_jobs
                    SET status = 'failed',
                        result_message = 'Interrupted by process restart',
                        finished_at = CURRENT_TIMESTAMP
                    WHERE status = 'running'
                    """
                )
                jobs_recovered = cursor.rowcount

                cursor.execute(
                    """
                    UPDATE proxies
                    SET status = 'available', assigned_account_uid = NULL
                    WHERE status = 'working'
                    """
                )
                proxies_released = cursor.rowcount

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    if jobs_recovered or proxies_released:
        logger.info(
            f"Orphan recovery completed: jobs_recovered={jobs_recovered}, proxies_released={proxies_released}"
        )
    return {"jobs_recovered": jobs_recovered, "proxies_released": proxies_released}


class PostHistoryRepository:
    """Repository tracking real-estate property post history and CRM coverage metrics."""

    @staticmethod
    def record_post(
        account_uid: str,
        property_id: str,
        action_name: str,
        product_code: Optional[str] = None,
        target_group: Optional[str] = None,
        post_type: Optional[str] = None,
        title: Optional[str] = None,
        status: str = "published",
    ) -> int:
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO post_history (
                    account_uid, property_id, product_code, action_name, target_group, post_type, title, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(account_uid or ""),
                    str(property_id or "custom"),
                    str(product_code) if product_code else None,
                    str(action_name),
                    str(target_group) if target_group else None,
                    str(post_type) if post_type else None,
                    str(title)[:200] if title else None,
                    str(status or "published"),
                ),
            )
            return int(cursor.lastrowid or 0)

    @staticmethod
    def get_recent_property_ids_for_account(account_uid: str, days: int = 14) -> Set[str]:
        if not account_uid or days <= 0:
            return set()
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                SELECT DISTINCT property_id FROM post_history
                WHERE account_uid = ?
                  AND status = 'published'
                  AND created_at >= datetime('now', ?)
                """,
                (str(account_uid), f"-{int(days)} days"),
            )
            return {str(r["property_id"]) for r in cursor.fetchall() if r["property_id"]}

    @staticmethod
    def get_recent_property_ids_for_group(target_group: str, days: int = 7) -> Set[str]:
        if not target_group or days <= 0:
            return set()
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                SELECT DISTINCT property_id FROM post_history
                WHERE LOWER(target_group) = LOWER(?)
                  AND status = 'published'
                  AND created_at >= datetime('now', ?)
                """,
                (str(target_group).strip(), f"-{int(days)} days"),
            )
            return {str(r["property_id"]) for r in cursor.fetchall() if r["property_id"]}

    @staticmethod
    def get_recent_groups_for_property(property_id: str, days: int = 7) -> Set[str]:
        if not property_id or days <= 0:
            return set()
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                SELECT DISTINCT target_group FROM post_history
                WHERE property_id = ?
                  AND target_group IS NOT NULL
                  AND target_group != ''
                  AND status = 'published'
                  AND created_at >= datetime('now', ?)
                """,
                (str(property_id), f"-{int(days)} days"),
            )
            return {str(r["target_group"]) for r in cursor.fetchall() if r["target_group"]}

    @staticmethod
    def get_property_post_counts(days: int = 7) -> Dict[str, int]:
        if days <= 0:
            return {}
        with get_db_cursor() as cursor:
            cursor.execute(
                """
                SELECT property_id, COUNT(*) as cnt
                FROM post_history
                WHERE status = 'published'
                  AND created_at >= datetime('now', ?)
                GROUP BY property_id
                """,
                (f"-{int(days)} days",),
            )
            return {str(r["property_id"]): int(r["cnt"]) for r in cursor.fetchall() if r["property_id"]}

    @staticmethod
    def get_coverage_summary(recent_limit: int = 8) -> Dict[str, Any]:
        with get_db_cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) as cnt FROM post_history WHERE status = 'published' AND date(created_at) = date('now')"
            )
            posts_today = int(cursor.fetchone()["cnt"])

            cursor.execute(
                "SELECT COUNT(*) as cnt, COUNT(DISTINCT property_id) as uniq_props FROM post_history WHERE status = 'published' AND created_at >= datetime('now', '-7 days')"
            )
            row_7d = cursor.fetchone()
            posts_7d = int(row_7d["cnt"])
            unique_properties_7d = int(row_7d["uniq_props"])

            cursor.execute(
                """
                SELECT property_id, COALESCE(MAX(product_code), property_id) as product_code,
                       COUNT(*) as count, MAX(created_at) as last_posted_at
                FROM post_history
                WHERE status = 'published' AND created_at >= datetime('now', '-7 days')
                GROUP BY property_id
                ORDER BY count DESC, last_posted_at DESC
                LIMIT 5
                """
            )
            top_properties = [dict(r) for r in cursor.fetchall()]

            cursor.execute(
                """
                SELECT id, account_uid, property_id, product_code, action_name, target_group, post_type, title, status, created_at
                FROM post_history
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(recent_limit)),),
            )
            recent_posts = [dict(r) for r in cursor.fetchall()]

        return {
            "posts_today": posts_today,
            "posts_7d": posts_7d,
            "unique_properties_7d": unique_properties_7d,
            "top_properties": top_properties,
            "recent_posts": recent_posts,
        }



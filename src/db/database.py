"""SQLite Database initialization and connection pool management."""

import getpass
import logging
import platform
import sqlite3
from contextlib import contextmanager
from src.core.constants import DB_PATH, DATA_DIR, DEFAULT_FB_APK_PATH, DEFAULT_OUTLOOK_APK_PATH, DEFAULT_WATERMARK_LOGO

logger = logging.getLogger(__name__)


def get_db_connection() -> sqlite3.Connection:
    """Returns a SQLite connection configured with WAL mode and thread safety."""
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-64000;")
    return conn


@contextmanager
def get_db_cursor():
    """Context manager for SQLite cursor with auto-commit/rollback."""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        yield cursor
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"Database error: {e}")
        raise e
    finally:
        conn.close()


_db_initialized = False


def init_db(force: bool = False):
    """Initializes SQLite database tables."""
    global _db_initialized
    if _db_initialized and not force:
        return

    with get_db_cursor() as cursor:
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT UNIQUE NOT NULL,
            username TEXT,
            password TEXT NOT NULL,
            two_fa TEXT,
            email TEXT,
            email_password TEXT,
            status TEXT DEFAULT 'idle',
            group_id INTEGER DEFAULT 1,
            rotation_day INTEGER,
            note TEXT,
            category TEXT DEFAULT 'real_estate',
            transaction_type TEXT DEFAULT 'rental',
            proxy_id INTEGER,
            container_id TEXT,
            device_profile_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Migration helper: ensure new columns exist in accounts table
        cursor.execute("PRAGMA table_info(accounts);")
        acc_cols = {col["name"] for col in cursor.fetchall()}
        if "username" not in acc_cols:
            cursor.execute("ALTER TABLE accounts ADD COLUMN username TEXT;")
        if "category" not in acc_cols:
            cursor.execute("ALTER TABLE accounts ADD COLUMN category TEXT DEFAULT 'real_estate';")
        if "transaction_type" not in acc_cols:
            cursor.execute("ALTER TABLE accounts ADD COLUMN transaction_type TEXT DEFAULT 'rental';")
        if "rotation_day" not in acc_cols:
            cursor.execute("ALTER TABLE accounts ADD COLUMN rotation_day INTEGER;")
        cursor.execute("UPDATE accounts SET rotation_day = (id % 7) WHERE rotation_day IS NULL;")


        cursor.execute("""
        CREATE TABLE IF NOT EXISTS proxies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            url TEXT UNIQUE NOT NULL,
            status TEXT DEFAULT 'available',
            current_proxy_http TEXT,
            assigned_account_uid TEXT,
            last_rotated_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Migration helper: ensure new columns exist in proxies table
        cursor.execute("PRAGMA table_info(proxies);")
        proxy_cols = {col["name"] for col in cursor.fetchall()}
        if "name" not in proxy_cols:
            cursor.execute("ALTER TABLE proxies ADD COLUMN name TEXT;")
        if "current_proxy_http" not in proxy_cols:
            cursor.execute("ALTER TABLE proxies ADD COLUMN current_proxy_http TEXT;")
        if "last_rotated_at" not in proxy_cols:
            cursor.execute("ALTER TABLE proxies ADD COLUMN last_rotated_at TIMESTAMP;")

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS device_profiles (
            id TEXT PRIMARY KEY,
            brand TEXT,
            manufacturer TEXT,
            model TEXT,
            product TEXT,
            device TEXT,
            board TEXT,
            hardware TEXT,
            fingerprint TEXT,
            android_id TEXT,
            imei TEXT,
            mac_address TEXT,
            serial TEXT,
            width INTEGER DEFAULT 720,
            height INTEGER DEFAULT 1280,
            dpi INTEGER DEFAULT 320,
            locale TEXT DEFAULT 'vi-VN',
            timezone TEXT DEFAULT 'Asia/Ho_Chi_Minh',
            sim_operator_name TEXT DEFAULT 'Viettel',
            sim_operator_numeric TEXT DEFAULT '45204',
            sim_country_iso TEXT DEFAULT 'vn'
        );
        """)

        cursor.execute("PRAGMA table_info(device_profiles);")
        dp_cols = {col["name"] for col in cursor.fetchall()}
        if "sim_operator_name" not in dp_cols:
            cursor.execute("ALTER TABLE device_profiles ADD COLUMN sim_operator_name TEXT DEFAULT 'Viettel';")
        if "sim_operator_numeric" not in dp_cols:
            cursor.execute("ALTER TABLE device_profiles ADD COLUMN sim_operator_numeric TEXT DEFAULT '45204';")
        if "sim_country_iso" not in dp_cols:
            cursor.execute("ALTER TABLE device_profiles ADD COLUMN sim_country_iso TEXT DEFAULT 'vn';")

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS redroid_instances (
            container_id TEXT PRIMARY KEY,
            container_name TEXT NOT NULL,
            adb_port INTEGER NOT NULL,
            scrcpy_port INTEGER,
            status TEXT DEFAULT 'stopped',
            account_uid TEXT,
            proxy_url TEXT,
            device_profile_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS automation_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_name TEXT NOT NULL,
            account_uid TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            result_message TEXT,
            params TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            completed_at TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            value TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS automation_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            group_tag TEXT DEFAULT 'default',
            account_uid TEXT NOT NULL,
            actions_json TEXT NOT NULL,
            current_step_index INTEGER DEFAULT 0,
            current_action TEXT,
            status TEXT CHECK(status IN ('pending', 'running', 'finished', 'failed')) DEFAULT 'pending',
            container_id TEXT,
            result_message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            started_at TIMESTAMP,
            finished_at TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS post_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_uid TEXT NOT NULL,
            property_id TEXT NOT NULL,
            product_code TEXT,
            action_name TEXT NOT NULL,
            target_group TEXT,
            post_type TEXT,
            title TEXT,
            status TEXT DEFAULT 'published',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_post_history_prop_created ON post_history(property_id, created_at);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_post_history_acc_created ON post_history(account_uid, created_at);"
        )

        default_containers_path = (
            f"/home/{getpass.getuser()}.guest/redroid_containers"
            if platform.system() == "Darwin"
            else str(DATA_DIR / "containers")
        )
        default_settings = [
            ("gemini_api_key", ""),
            ("usb4g_proxy_api_key", ""),
            ("gemini_model", "gemini-3.8-flash"),
            ("gemini_vision_model", "gemini-4-hydrogen"),
            ("gemini_fallback_model", "gemini-3.5-flash-lite"),
            ("crm_server_url", "http://192.168.1.12:3000"),
            ("data_source", "crm"),
            ("watermark_logo_path", str(DEFAULT_WATERMARK_LOGO)),
            ("watermark_opacity", "0.75"),
            ("watermark_scale", "0.22"),
            ("contact_name", "Đ. Bình"),
            ("contact_phone", "0375155525"),
            ("contact_telegram", "@dinhbinhnguyen"),
            ("rotation_anchor_mode", "explicit_column"),
            ("strict_verify_container_ip_before_launch", "true"),
            ("block_quic_udp_443", "true"),
            ("per_session_image_perturbation", "true"),
            ("inject_device_camera_exif", "true"),
            ("dedup_same_property_in_group_days", "7"),
            ("dedup_same_property_per_account_days", "14"),
            ("prioritize_least_posted_properties", "true"),
            ("container", default_containers_path),
            ("DEFAULT_FB_APK_PATH", str(DEFAULT_FB_APK_PATH)),
            ("DEFAULT_OUTLOOK_APK_PATH", str(DEFAULT_OUTLOOK_APK_PATH)),
        ]
        for name, default_val in default_settings:
            cursor.execute(
                "INSERT INTO settings (name, value) VALUES (?, ?) ON CONFLICT(name) DO NOTHING;",
                (name, default_val),
            )
        _db_initialized = True
        logger.debug("Database tables initialized successfully.")


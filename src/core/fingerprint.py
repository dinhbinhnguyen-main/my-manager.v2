"""Device fingerprint generator and Treble prop synchronizer for Redroid instances."""

import os
import random
import re
import secrets
import uuid
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from src.core.constants import DEFAULT_REDROID_IMAGE
from src.core.device_templates import (
    DEVICE_TEMPLATES,
    extract_android_version,
    get_templates_for_android_version,
)

# Real hardware vendor MAC OUIs mapped by device brand (never Xen 00:16:3e or Docker 02:42:*)
BRAND_MAC_OUIS: Dict[str, List[str]] = {
    "samsung": ["fc:aa:b6", "d0:c5:f3", "8c:f5:a3", "cc:07:ab"],
    "google": ["3c:5a:b4", "f4:f5:d8", "a4:77:33"],
    "xiaomi": ["64:cc:2e", "28:6c:07", "78:11:dc", "50:64:2b"],
    "redmi": ["64:cc:2e", "28:6c:07", "78:11:dc"],
    "poco": ["64:cc:2e", "50:64:2b", "78:11:dc"],
    "oppo": ["a8:2b:b9", "2c:5b:b8", "e8:50:8b"],
    "oneplus": ["c0:ee:fb", "ac:37:43", "94:65:2d"],
    "realme": ["a8:2b:b9", "e8:50:8b", "2c:5b:b8"],
    "vivo": ["b8:8a:60", "c4:8e:8f", "34:80:b3"],
    "iqoo": ["b8:8a:60", "c4:8e:8f", "34:80:b3"],
    "sony": ["00:1e:45", "30:75:12", "40:b8:37"],
    "asus": ["ac:22:0b", "04:d9:f5", "2c:4d:54"],
    "nothing": ["2c:be:eb", "74:d0:2b"],
}

DEFAULT_MOBILE_OUIS: List[str] = ["fc:aa:b6", "3c:5a:b4", "64:cc:2e", "a8:2b:b9", "c0:ee:fb"]

VN_CARRIERS: List[Dict[str, str]] = [
    {"name": "Viettel", "numeric": "45204", "iso": "vn"},
    {"name": "Vinaphone", "numeric": "45202", "iso": "vn"},
    {"name": "Mobifone", "numeric": "45201", "iso": "vn"},
]


def detect_redroid_android_version(image: Optional[str] = None) -> int:
    """Detects major Android OS version from a Redroid Docker image tag."""
    img = (image or os.getenv("REDROID_IMAGE") or DEFAULT_REDROID_IMAGE or "").lower()
    m = re.search(r":(\d+)(?:\.\d+)*", img)
    if m:
        try:
            ver = int(m.group(1))
            if 9 <= ver <= 16:
                return ver
        except ValueError:
            pass
    return 11


def _parse_fingerprint_parts(fingerprint: str) -> Tuple[str, str, str]:
    """Extracts (android_ver, build_id, incremental) from a standard Android build fingerprint."""
    m = re.search(r":(\d+(?:\.\d+)*)/([^/]+)/([^:]+):", fingerprint or "")
    if m:
        return m.group(1), m.group(2), m.group(3)
    return "11", "RP1A.200720.012", "eng.20240527"


def is_valid_hardware_mac(mac: Optional[str]) -> bool:
    """Returns True if MAC is a valid 6-octet address not using Xen (00:16:3e) or Docker (02:42) prefixes."""
    if not mac:
        return False
    norm = mac.strip().lower()
    if not re.match(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$", norm):
        return False
    if norm.startswith("00:16:3e:") or norm.startswith("02:42:"):
        return False
    return True


def is_valid_imei_15(imei: Optional[str]) -> bool:
    """Returns True if IMEI is exactly 15 digits and passes Luhn check."""
    if not imei or not re.match(r"^\d{15}$", imei.strip()):
        return False
    digits = [int(c) for c in imei.strip()]
    total = 0
    for idx, d in enumerate(digits[:-1]):
        if idx % 2 != 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    check = (10 - (total % 10)) % 10
    return check == digits[-1]


class DeviceProfile(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    brand: str
    manufacturer: str
    model: str
    product: str
    device: str
    board: str
    hardware: str
    fingerprint: str
    android_id: str
    imei: str
    mac_address: str
    serial: str
    width: int = 720
    height: int = 1280
    dpi: int = 320
    locale: str = "vi-VN"
    timezone: str = "Asia/Ho_Chi_Minh"
    sim_operator_name: str = "Viettel"
    sim_operator_numeric: str = "45204"
    sim_country_iso: str = "vn"

    def to_build_prop_dict(self) -> Dict[str, str]:
        """Returns comprehensive system, vendor, odm, product, and bootimage build properties."""
        ver, build_id, incremental = _parse_fingerprint_parts(self.fingerprint)
        flavor = f"{self.product}-user"
        hw = self.hardware if (self.hardware and self.hardware != "redroid") else "qcom"

        props: Dict[str, str] = {
            # Core Product & Hardware
            "ro.product.brand": self.brand,
            "ro.product.manufacturer": self.manufacturer,
            "ro.product.model": self.model,
            "ro.product.name": self.product,
            "ro.product.device": self.device,
            "ro.product.board": self.board,
            "ro.build.product": self.device,
            "ro.board.platform": self.board,
            "ro.serialno": self.serial,
            "ro.boot.serialno": self.serial,
            "ro.bootloader": incremental,
            "ro.boot.bootloader": incremental,
            "ro.build.characteristics": "nosdcard",
            "ro.radio.noril": "no",
            # Build Signature (scrub userdebug / test-keys / redroid builder)
            "ro.build.fingerprint": self.fingerprint,
            "ro.build.id": build_id,
            "ro.build.version.incremental": incremental,
            "ro.build.type": "user",
            "ro.build.tags": "release-keys",
            "ro.build.flavor": flavor,
            "ro.build.display.id": f"{build_id}.{incremental}",
            "ro.build.description": f"{flavor} {ver} {build_id} {incremental} release-keys",
            "ro.build.user": "dpi",
            "ro.build.host": "SWDD6805",
            # Region & Telephony
            "persist.sys.timezone": self.timezone,
            "persist.sys.locale": self.locale,
            "ro.product.locale": self.locale,
            "gsm.sim.operator.alpha": self.sim_operator_name,
            "gsm.sim.operator.numeric": self.sim_operator_numeric,
            "gsm.sim.operator.iso-country": self.sim_country_iso,
            "gsm.operator.alpha": self.sim_operator_name,
            "gsm.operator.numeric": self.sim_operator_numeric,
            "gsm.operator.iso-country": self.sim_country_iso,
        }

        # Treble Partitions (including Android 12+ *_dlkm partitions that otherwise leak 'redroid' / 'test-keys')
        for part in ("system", "vendor", "odm", "product", "system_ext", "vendor_dlkm", "system_dlkm", "odm_dlkm"):
            props[f"ro.product.{part}.brand"] = self.brand
            props[f"ro.product.{part}.manufacturer"] = self.manufacturer
            props[f"ro.product.{part}.model"] = self.model
            props[f"ro.product.{part}.name"] = self.product
            props[f"ro.product.{part}.device"] = self.device

        for part in ("system", "vendor", "odm", "product", "system_ext", "bootimage", "vendor_dlkm", "system_dlkm", "odm_dlkm"):
            props[f"ro.{part}.build.fingerprint"] = self.fingerprint
            props[f"ro.{part}.build.id"] = build_id
            props[f"ro.{part}.build.tags"] = "release-keys"
            props[f"ro.{part}.build.type"] = "user"
            props[f"ro.{part}.build.version.incremental"] = incremental

        return props


def generate_random_mac(brand: Optional[str] = None) -> str:
    """Generates a realistic hardware MAC address matching the device brand OUI."""
    brand_key = (brand or "").strip().lower()
    oui_pool = BRAND_MAC_OUIS.get(brand_key, DEFAULT_MOBILE_OUIS)
    oui = random.choice(oui_pool)
    suffix = [f"{random.randint(0x00, 0xFF):02x}" for _ in range(3)]
    return f"{oui}:{':'.join(suffix)}"


def generate_random_imei() -> str:
    """Generates a realistic 15-digit IMEI with Luhn check digit (14-digit payload + 1 check digit)."""
    tac = str(random.choice(["35209904", "35489054", "86420199", "35928110"]))
    fac_serial = f"{random.randint(0, 999999):06d}"
    raw = tac + fac_serial  # 8 + 6 = 14 digits

    total = 0
    for i, digit in enumerate(raw):
        n = int(digit)
        if i % 2 != 0:
            n *= 2
            if n > 9:
                n -= 9
        total += n

    check_digit = (10 - (total % 10)) % 10
    return raw + str(check_digit)


def generate_device_profile(
    template_index: Optional[int] = None,
    android_version: Optional[int] = None,
    brand: Optional[str] = None,
) -> DeviceProfile:
    """Generates a unique realistic Device Profile matching the target Redroid Android version."""
    target_ver = android_version if android_version is not None else detect_redroid_android_version()
    if template_index is not None and 0 <= template_index < len(DEVICE_TEMPLATES):
        tmpl = DEVICE_TEMPLATES[template_index]
    else:
        pool = get_templates_for_android_version(android_version=target_ver, brand=brand)
        tmpl = random.choice(pool)

    android_id = secrets.token_hex(8)
    serial = secrets.token_hex(6).upper()
    carrier = random.choice(VN_CARRIERS)

    return DeviceProfile(
        brand=tmpl["brand"],
        manufacturer=tmpl["manufacturer"],
        model=tmpl["model"],
        product=tmpl["product"],
        device=tmpl["device"],
        board=tmpl["board"],
        hardware=tmpl["hardware"],
        fingerprint=tmpl["fingerprint"],
        android_id=android_id,
        imei=generate_random_imei(),
        mac_address=generate_random_mac(brand=tmpl["brand"]),
        serial=serial,
        sim_operator_name=carrier["name"],
        sim_operator_numeric=carrier["numeric"],
        sim_country_iso=carrier["iso"],
    )


def normalize_persisted_profile(
    profile: DeviceProfile,
    target_android_ver: Optional[int] = None,
    reset_identity: bool = False,
) -> Tuple[DeviceProfile, bool]:
    """
    Normalizes an existing DB DeviceProfile to match `target_android_ver`, 15-digit Luhn IMEI,
    and real vendor MAC OUI while preserving `width`, `height`, `dpi`, `android_id`, `serial`,
    and `brand` (unless `reset_identity=True`).
    Returns `(updated_profile, changed)`.
    """
    target_ver = target_android_ver if target_android_ver is not None else detect_redroid_android_version()
    updates: Dict[str, object] = {}

    fp_ver = extract_android_version(profile.fingerprint)
    is_google = (profile.brand or "").strip().lower() == "google"
    if fp_ver != target_ver or is_google:
        requested_brand = None if is_google else profile.brand
        pool = get_templates_for_android_version(android_version=target_ver, brand=requested_brand)
        tmpl = random.choice(pool)
        updates.update({
            "brand": tmpl["brand"],
            "manufacturer": tmpl["manufacturer"],
            "model": tmpl["model"],
            "product": tmpl["product"],
            "device": tmpl["device"],
            "board": tmpl["board"],
            "hardware": tmpl["hardware"],
            "fingerprint": tmpl["fingerprint"],
        })
    elif not profile.hardware or profile.hardware.strip().lower() == "redroid":
        updates["hardware"] = "qcom"

    effective_brand = str(updates.get("brand", profile.brand))
    if not is_valid_imei_15(profile.imei):
        updates["imei"] = generate_random_imei()

    if not is_valid_hardware_mac(profile.mac_address):
        updates["mac_address"] = generate_random_mac(brand=effective_brand)

    if reset_identity:
        updates["android_id"] = secrets.token_hex(8)
        updates["serial"] = secrets.token_hex(6).upper()

    if not updates:
        return profile, False

    return profile.model_copy(update=updates), True

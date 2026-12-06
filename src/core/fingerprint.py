"""Device fingerprint generator for Redroid instances."""

import random
import secrets
import uuid
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from src.core.device_templates import DEVICE_TEMPLATES

# Real hardware vendor MAC OUIs mapped by device brand (never Xen virtual OUI 00:16:3e)
BRAND_MAC_OUIS: Dict[str, List[str]] = {
    "samsung": ["fc:aa:b6", "d0:c5:f3", "8c:f5:a3", "cc:07:ab"],
    "google": ["3c:5a:b4", "f4:f5:d8", "a4:77:33"],
    "xiaomi": ["64:cc:2e", "28:6c:07", "78:11:dc", "50:64:2b"],
    "redmi": ["64:cc:2e", "28:6c:07", "78:11:dc"],
    "poco": ["64:cc:2e", "50:64:2b", "78:11:dc"],
    "oppo": ["a8:2b:b9", "2c:5b:b8", "e8:50:8b"],
    "oneplus": ["c0:ee:fb", "ac:37:43", "94:65:2d"],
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
        return {
            "ro.product.brand": self.brand,
            "ro.product.manufacturer": self.manufacturer,
            "ro.product.model": self.model,
            "ro.product.name": self.product,
            "ro.product.device": self.device,
            "ro.product.board": self.board,
            "ro.build.fingerprint": self.fingerprint,
            "ro.serialno": self.serial,
            "persist.sys.timezone": self.timezone,
            "persist.sys.locale": self.locale,
            "gsm.sim.operator.alpha": self.sim_operator_name,
            "gsm.sim.operator.numeric": self.sim_operator_numeric,
            "gsm.sim.operator.iso-country": self.sim_country_iso,
        }


def generate_random_mac(brand: Optional[str] = None) -> str:
    """Generates a realistic hardware MAC address matching the device brand OUI."""
    brand_key = (brand or "").strip().lower()
    oui_pool = BRAND_MAC_OUIS.get(brand_key, DEFAULT_MOBILE_OUIS)
    oui = random.choice(oui_pool)
    suffix = [f"{random.randint(0x00, 0xFF):02x}" for _ in range(3)]
    return f"{oui}:{':'.join(suffix)}"


def generate_random_imei() -> str:
    """Generates a realistic 15-digit IMEI with Luhn check digit."""
    tac = str(random.choice([352099, 354890, 864201, 359281]))
    fac_serial = f"{random.randint(0, 999999):06d}"
    raw = tac + fac_serial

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


def generate_device_profile(template_index: Optional[int] = None) -> DeviceProfile:
    """Generates a unique realistic Device Profile for Redroid."""
    if template_index is None or template_index >= len(DEVICE_TEMPLATES):
        tmpl = random.choice(DEVICE_TEMPLATES)
    else:
        tmpl = DEVICE_TEMPLATES[template_index]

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

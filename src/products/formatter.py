"""Real-estate field normalization and Vietnamese listing formatter."""

import re
from typing import Any, Dict, Optional, Tuple

from src.db.repository import SettingRepository

REAL_ESTATE_CATEGORY_MAP = {
    "townhouse": "Nhà phố",
    "street_front_house": "Nhà mặt tiền",
    "apartment_condo": "Căn hộ/Chung cư",
    "villa": "Biệt thự",
    "land_plot": "Đất nền",
    "warehouse_yard": "Kho/Bãi",
    "business_premises": "Mặt bằng kinh doanh",
    "hotel": "Khách sạn",
    "homestay": "Homestay",
}

CRM_PROPERTY_TYPE_MAP = {
    "TOWNHOUSE": "Nhà phố",
    "STREET_FRONT_HOUSE": "Nhà mặt tiền",
    "APARTMENT": "Căn hộ/Chung cư",
    "VILLA": "Biệt thự",
    "LAND": "Đất nền",
    "WAREHOUSE": "Kho/Bãi",
    "BUSINESS_PREMISES": "Mặt bằng kinh doanh",
    "HOTEL": "Khách sạn",
    "HOMESTAY": "Homestay",
}

CRM_ACCESS_TYPE_MAP = {
    "CAR_TO_DOOR": "Đường xe hơi tới cửa",
    "CAR_PARKING": "Đường ô tô tránh nhau",
    "MOTORBIKE": "Đường xe máy",
    "WALKING": "Đường đi bộ",
}

CRM_FURNITURE_MAP = {
    "FULL": "Đầy đủ nội thất",
    "BASIC": "Nội thất cơ bản",
    "EMPTY": "Không nội thất",
}

TRANSACTION_TYPE_MAP = {
    "rental": "Cho thuê",
    "rent": "Cho thuê",
    "thue": "Cho thuê",
    "cho_thue": "Cho thuê",
    "1": "Cho thuê",
    "sale": "Bán",
    "ban": "Bán",
    "0": "Bán",
    "transfer": "Sang nhượng",
    "sang_nhuong": "Sang nhượng",
    "2": "Sang nhượng",
}

LEGAL_MAP = {
    "vi_bang_purchase": "Mua bán vi bằng",
    "shared_agriculture_deed": "Sổ nông nghiệp chung",
    "agricultural_land_shared": "Sổ nông nghiệp chung",
    "decentralized_agriculture_deed": "Sổ nông nghiệp phân quyền",
    "agricultural_land_fractional": "Sổ nông nghiệp phân quyền",
    "private_agriculture_deed": "Sổ nông nghiệp riêng",
    "agricultural_land_private": "Sổ nông nghiệp riêng",
    "shared_construction_deed": "Sổ xây dựng chung",
    "building_land_shared": "Sổ xây dựng chung",
    "decentralized_construction_deed": "Sổ xây dựng phân quyền",
    "building_land_fractional": "Sổ xây dựng phân quyền",
    "private_construction_deed": "Sổ xây dựng riêng",
    "building_land_private": "Sổ xây dựng riêng",
}

BUILDING_LINE_MAP = {
    "car_access_road": "Đường xe hơi",
    "motorbike_access_road": "Đường xe máy",
    "motorcycle_access_road": "Đường xe máy",
}

FURNITURE_MAP = {
    "no_furniture": "Không nội thất",
    "basic_furniture": "Nội thất cơ bản",
    "full_furniture": "Đầy đủ nội thất",
}


def format_ward(ward_raw: Any) -> str:
    """Cleans and standardizes ward names (e.g. phuong_8_lam_vien -> Phường 8)."""
    if not ward_raw:
        return ""
    w = str(ward_raw).strip()
    if w.isdigit():
        return f"Phường {w}" if w != "0" else ""
    m = re.match(r"(?i)phuong_(\d+)", w)
    if m:
        return f"Phường {m.group(1)}"
    m_xa = re.match(r"(?i)xa_([^_]+)", w)
    if m_xa:
        return f"Xã {m_xa.group(1).title()}"
    m_tt = re.match(r"(?i)thi_tran_([^_]+)", w)
    if m_tt:
        return f"Thị trấn {m_tt.group(1).title()}"
    return w.replace("_", " ").title()


def format_district(district_raw: Any) -> str:
    d = str(district_raw or "Đà Lạt").strip().lower()
    if d in ("0", "dac_lat", "da_lat", "đà lạt"):
        return "Đà Lạt"
    if d in ("lac_duong", "lạc dương"):
        return "Lạc Dương"
    return str(district_raw).replace("_", " ").title()


def format_province(province_raw: Any) -> str:
    p = str(province_raw or "Lâm Đồng").strip().lower()
    if p in ("0", "lam_dong", "lâm đồng"):
        return "Lâm Đồng"
    return str(province_raw).replace("_", " ").title()


def normalize_transaction_type(raw: Any) -> str:
    trans_clean = str(raw or "").lower().strip()
    if trans_clean in ("rent", "rental", "thue", "cho_thue", "1"):
        return "rental"
    if trans_clean in ("transfer", "sang_nhuong", "2"):
        return "transfer"
    return "sale"


def format_product_summary(
    product: Dict[str, Any],
    title_tpl: Optional[str] = None,
    desc_tpl: Optional[str] = None,
) -> Tuple[str, str]:
    """Formats a CRM product dict into Vietnamese listing title and description."""
    contact_phone = SettingRepository.get("contact_phone", "0375 155 525") or "0375 155 525"
    contact_telegram = SettingRepository.get("contact_telegram", "@dinhbinhnguyen") or "@dinhbinhnguyen"
    contact_name = SettingRepository.get("contact_name", "Đ. Bình") or "Đ. Bình"

    raw_cat = str(product.get("category", "")).lower().strip()
    cat_vn = REAL_ESTATE_CATEGORY_MAP.get(raw_cat, raw_cat.replace("_", " ").title() if raw_cat else "Nhà đất")

    raw_trans = str(product.get("transaction_type", "")).lower().strip()
    trans_vn = TRANSACTION_TYPE_MAP.get(raw_trans, "Cho thuê" if raw_trans in ("1", "rental") else "Bán")
    trans_key = normalize_transaction_type(raw_trans)
    is_rental = trans_key == "rental"

    street = str(product.get("street", "") or "").strip().title()
    ward = format_ward(product.get("ward", ""))
    district = format_district(product.get("district", "Đà Lạt"))
    province = format_province(product.get("province", "Lâm Đồng"))
    location_str = ", ".join(p for p in [street, ward, district] if p) or f"{district}, {province}"

    area = product.get("area", 0)
    raw_price = product.get("price", 0)
    unit = str(product.get("unit", "")).lower().strip()

    price_label = "Giá thuê" if is_rental else "Giá bán"
    try:
        p_val = float(raw_price)
        if "billion" in unit or (not is_rental and 0 < p_val < 1000):
            price_val_str, unit_str = f"{p_val:g}", "tỷ"
            price_label = "Giá bán"
        elif "million_per_month" in unit or (is_rental and 0 < p_val < 100):
            price_val_str, unit_str = f"{p_val:g}", "triệu/tháng"
        elif "million" in unit:
            price_val_str = f"{p_val:g}"
            unit_str = "triệu/tháng" if is_rental else "triệu"
        elif p_val >= 1_000_000_000:
            price_val_str, unit_str = f"{p_val / 1_000_000_000:g}", "tỷ"
        elif p_val >= 1_000_000:
            price_val_str = f"{p_val / 1_000_000:g}"
            unit_str = "triệu/tháng" if is_rental else "triệu"
        elif p_val >= 1000:
            price_val_str, unit_str = f"{p_val:,.0f} VNĐ", ""
        else:
            price_val_str, unit_str = "Thỏa thuận", ""
    except Exception:
        price_val_str, unit_str = str(raw_price), ""

    price_full = f"{price_val_str} {unit_str}".strip()

    raw_legal = str(product.get("legal", "")).lower().strip()
    legal_vn = LEGAL_MAP.get(raw_legal, raw_legal.replace("_", " ").title() if raw_legal not in ("none", "", "0") else "")

    raw_bline = str(product.get("building_line", "")).lower().strip()
    bline_vn = BUILDING_LINE_MAP.get(raw_bline, raw_bline.replace("_", " ").title() if raw_bline not in ("none", "", "0") else "")

    raw_furn = str(product.get("furniture", "")).lower().strip()
    furn_vn = FURNITURE_MAP.get(raw_furn, raw_furn.replace("_", " ").title() if raw_furn not in ("none", "", "0") else "")

    structure = product.get("structure")
    struct_str = f"{int(structure)}" if structure and str(structure) not in ("0", "0.0") else "1"
    func_str = str(product.get("function", "") or "").strip()
    raw_desc = str(product.get("description", "") or "").strip()

    replacements = {
        "<transaction_type>": trans_vn,
        "<category>": cat_vn,
        "<price>": price_val_str,
        "<unit>": f" {unit_str}".rstrip(),
        "<street>": street,
        "<ward>": ward,
        "<district>": district,
        "<province>": province,
        "<area>": f"{area:g}" if isinstance(area, (int, float)) else str(area),
        "<structure>": struct_str,
        "<function>": func_str,
        "<building_line>": bline_vn,
        "<furniture>": furn_vn,
        "<legal>": legal_vn,
        "<description>": raw_desc,
        "<phone_number>": f"{contact_phone} (Zalo/WhatsApp)",
        "<name>": f"{contact_name} | Telegram: {contact_telegram}",
        "<phone_number_icon>": f"{contact_phone} (Zalo/WhatsApp)",
        "<pid>": str(product.get("pid", "") or ""),
        "<icon>": "🏡",
    }

    if title_tpl:
        title = title_tpl
        for k, v in replacements.items():
            title = title.replace(k, str(v))
        title = re.sub(r"\s+", " ", title).strip()
    else:
        title = f"[{trans_vn} {cat_vn} {price_full}] 🏡 {ward}, {district}, {province}".strip()

    if desc_tpl:
        desc = desc_tpl
        for k, v in replacements.items():
            desc = desc.replace(k, str(v))
        if contact_telegram not in desc:
            desc += f"\n☎️ Liên hệ: {contact_phone} (Zalo/WhatsApp) - {contact_name} | Telegram: {contact_telegram}"
    else:
        desc_lines = [
            f"[{trans_vn} {cat_vn} {price_full}]",
            f"📍 Vị trí: {location_str}",
            f"📐 Diện tích: {area} m2",
            f"💰 {price_label}: {price_full}",
        ]
        if struct_str:
            desc_lines.append(f"🏗 Kết cấu: {struct_str} tầng")
        if func_str:
            desc_lines.append(f"🛏 Công năng: {func_str}")
        if bline_vn:
            desc_lines.append(f"🚗 Lối vào: {bline_vn}")
        if furn_vn:
            desc_lines.append(f"🛋 Nội thất: {furn_vn}")
        if legal_vn:
            desc_lines.append(f"📜 Pháp lý: {legal_vn}")
        if raw_desc:
            desc_lines.append(f"📝 Mô tả chi tiết:\n{raw_desc}")
        desc_lines.append(f"☎️ Liên hệ: {contact_phone} (Zalo/WhatsApp) - {contact_name} | Telegram: {contact_telegram}")
        desc = "\n".join(desc_lines)

    return title, desc

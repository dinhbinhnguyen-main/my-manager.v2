"""Image watermark helper using Pillow with per-session anti-duplicate perturbation and EXIF."""

import datetime
import logging
import os
import random
from pathlib import Path
from typing import Any, Optional

from src.core.constants import DEFAULT_WATERMARK_LOGO
from src.db.repository import SettingRepository

logger = logging.getLogger(__name__)


def _is_setting_enabled(key: str, default: str = "true") -> bool:
    try:
        val = SettingRepository.get(key, default)
        return str(val).strip().lower() not in ("false", "0", "no", "off")
    except Exception:
        return default.lower() == "true"


def _build_device_exif_bytes(main_img: Any, device_profile: Optional[Any] = None) -> Optional[bytes]:
    """Builds minimal realistic camera EXIF bytes matching the account's DeviceProfile."""
    try:
        make = getattr(device_profile, "manufacturer", None) or getattr(device_profile, "brand", None) or "samsung"
        model = getattr(device_profile, "model", None) or "SM-S918B"
        software = getattr(device_profile, "product", None) or "Android Camera"

        capture_dt = datetime.datetime.now() - datetime.timedelta(
            hours=random.randint(1, 72),
            minutes=random.randint(0, 59),
            seconds=random.randint(0, 59),
        )
        dt_str = capture_dt.strftime("%Y:%m:%d %H:%M:%S")

        exif = main_img.getexif()
        exif[0x010F] = str(make)
        exif[0x0110] = str(model)
        exif[0x0131] = str(software)
        exif[0x0132] = dt_str
        exif_ifd = exif.get_ifd(0x8769)
        exif_ifd[0x9003] = dt_str  # DateTimeOriginal
        exif_ifd[0x9004] = dt_str  # DateTimeDigitized
        return exif.tobytes()
    except Exception as e:
        logger.debug(f"Could not build EXIF metadata: {e}")
        return None


def apply_watermark_to_image(
    source_path: str,
    dest_path: str,
    contact_name: Optional[str] = None,
    contact_phone: Optional[str] = None,
    unique_session: Optional[bool] = None,
    inject_exif: Optional[bool] = None,
    device_profile: Optional[Any] = None,
) -> bool:
    """
    Applies centered logo watermark (Screen blend) and bottom-right contact badge.
    When `unique_session` is enabled, applies subtle micro-crop, brightness/contrast jitter,
    watermark coordinate jitter, randomized JPEG quality, and device camera EXIF so every
    post gets a unique MD5/pHash.
    """
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFont, ImageOps

    use_unique = (
        _is_setting_enabled("per_session_image_perturbation", "true")
        if unique_session is None
        else bool(unique_session)
    )
    use_exif = (
        _is_setting_enabled("inject_device_camera_exif", "true")
        if inject_exif is None
        else bool(inject_exif)
    )

    dest_file = Path(dest_path)
    if not use_unique and dest_file.exists() and dest_file.stat().st_size > 0:
        return True

    if not os.path.exists(source_path):
        return False

    try:
        # Transpose using source orientation and strip original metadata by converting to fresh RGB canvas
        with Image.open(source_path) as opened:
            main_img = ImageOps.exif_transpose(opened).convert("RGB")

        main_w, main_h = main_img.size

        if use_unique and main_w >= 80 and main_h >= 80:
            # 1. Micro-crop 0.8% - 2.0% randomly from edges to alter pixel geometry & pHash
            left = int(main_w * random.uniform(0.004, 0.010))
            right = int(main_w * random.uniform(0.004, 0.010))
            top = int(main_h * random.uniform(0.004, 0.010))
            bottom = int(main_h * random.uniform(0.004, 0.010))
            if (main_w - left - right) >= 40 and (main_h - top - bottom) >= 40:
                main_img = main_img.crop((left, top, main_w - right, main_h - bottom))
                main_w, main_h = main_img.size

            # 2. Micro-brightness & contrast perturbation (±1.5%)
            main_img = ImageEnhance.Brightness(main_img).enhance(random.uniform(0.985, 1.015))
            main_img = ImageEnhance.Contrast(main_img).enhance(random.uniform(0.985, 1.015))

        logo_candidates = [
            SettingRepository.get("watermark_logo_path"),
            str(DEFAULT_WATERMARK_LOGO),
        ]
        logo_file = next((p for p in logo_candidates if p and os.path.exists(p)), None)

        if logo_file:
            try:
                logo = Image.open(logo_file).convert("RGBA")
                ps = float(SettingRepository.get("watermark_scale", 0.22) or 0.22)
                opacity = float(SettingRepository.get("watermark_opacity", 0.75) or 0.75)

                new_logo_w = max(40, int(main_w * ps))
                new_logo_h = max(40, int(logo.height * (new_logo_w / logo.width)))
                resized_logo = logo.resize((new_logo_w, new_logo_h), Image.LANCZOS)

                jitter_x = random.choice([-1, 1]) * random.randint(4, 10) if use_unique else 0
                jitter_y = random.choice([-1, 1]) * random.randint(4, 10) if use_unique else 0
                pos_x = max(0, min(main_w - new_logo_w, (main_w - new_logo_w) // 2 + jitter_x))
                pos_y = max(0, min(main_h - new_logo_h, (main_h - new_logo_h) // 2 + jitter_y))

                area = main_img.crop((pos_x, pos_y, pos_x + new_logo_w, pos_y + new_logo_h))
                screened = ImageChops.screen(area, resized_logo.convert("RGB"))
                alpha = resized_logo.split()[-1].point(lambda p: int(p * opacity))
                main_img.paste(Image.composite(screened, area, alpha), (pos_x, pos_y))
            except Exception as le:
                logger.warning(f"Error applying logo watermark from {logo_file}: {le}")

        name = contact_name or SettingRepository.get("contact_name", "Đ. Bình") or "Đ. Bình"
        phone = contact_phone or SettingRepository.get("contact_phone", "0375155525") or "0375155525"

        if name or phone:
            try:
                overlay = Image.new("RGBA", main_img.size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)

                name_text = f"{name}"
                phone_text = f"LH/Zalo: {phone}"

                font_candidates = [
                    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                    "/System/Library/Fonts/Supplemental/Arial.ttf",
                    "/System/Library/Fonts/Helvetica.ttc",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                    "C:\\Windows\\Fonts\\arialbd.ttf",
                ]
                font_path = next((f for f in font_candidates if os.path.exists(f)), None)

                scale_base = max(14, int(main_w * 0.022))
                if font_path:
                    font_name = ImageFont.truetype(font_path, scale_base)
                    font_phone = ImageFont.truetype(font_path, int(scale_base * 1.2))
                else:
                    font_name = ImageFont.load_default()
                    font_phone = ImageFont.load_default()

                bbox_name = draw.textbbox((0, 0), name_text, font=font_name)
                bbox_phone = draw.textbbox((0, 0), phone_text, font=font_phone)

                text_w = max(bbox_name[2] - bbox_name[0], bbox_phone[2] - bbox_phone[0])
                text_h = (bbox_name[3] - bbox_name[1]) + (bbox_phone[3] - bbox_phone[1]) + 10

                pad_x = int(main_w * 0.02)
                pad_y = int(main_h * 0.015)
                box_w = text_w + pad_x * 2
                box_h = text_h + pad_y * 2

                margin = int(main_w * 0.025)
                badge_jx = random.randint(2, 8) if use_unique else 0
                badge_jy = random.randint(2, 8) if use_unique else 0
                x1 = max(4, main_w - margin - box_w - badge_jx)
                y1 = max(4, main_h - margin - box_h - badge_jy)
                x2 = min(main_w - 2, x1 + box_w)
                y2 = min(main_h - 2, y1 + box_h)

                draw.rounded_rectangle(
                    [x1, y1, x2, y2],
                    radius=12,
                    fill=(15, 23, 42, 195),
                    outline=(255, 255, 255, 70),
                    width=1,
                )
                draw.text((x1 + pad_x, y1 + pad_y), name_text, font=font_name, fill=(226, 232, 240, 240))
                draw.text(
                    (x1 + pad_x, y1 + pad_y + (bbox_name[3] - bbox_name[1]) + 8),
                    phone_text,
                    font=font_phone,
                    fill=(250, 204, 21, 255),
                )

                main_img = Image.alpha_composite(main_img.convert("RGBA"), overlay).convert("RGB")
            except Exception as be:
                logger.warning(f"Error drawing contact badge: {be}")

        dest_file.parent.mkdir(parents=True, exist_ok=True)
        quality = random.randint(88, 94) if use_unique else 92
        save_kwargs: dict = {"quality": quality}
        if use_exif:
            exif_bytes = _build_device_exif_bytes(main_img, device_profile=device_profile)
            if exif_bytes:
                save_kwargs["exif"] = exif_bytes

        main_img.save(str(dest_file), "JPEG", **save_kwargs)
        return True
    except Exception as e:
        logger.error(f"Error applying watermark to {source_path}: {e}")
        return False

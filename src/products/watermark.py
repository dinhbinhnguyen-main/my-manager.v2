"""Image watermark helper using Pillow."""

import os
import logging
from pathlib import Path
from typing import Optional

from src.core.constants import DEFAULT_WATERMARK_LOGO
from src.db.repository import SettingRepository

logger = logging.getLogger(__name__)


def apply_watermark_to_image(
    source_path: str,
    dest_path: str,
    contact_name: Optional[str] = None,
    contact_phone: Optional[str] = None,
) -> bool:
    """Applies centered logo watermark (Screen blend) and bottom-right contact badge."""
    from PIL import Image, ImageChops, ImageDraw, ImageFont

    dest_file = Path(dest_path)
    if dest_file.exists() and dest_file.stat().st_size > 0:
        return True

    if not os.path.exists(source_path):
        return False

    try:
        main_img = Image.open(source_path).convert("RGB")
        main_w, main_h = main_img.size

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

                pos_x = (main_w - new_logo_w) // 2
                pos_y = (main_h - new_logo_h) // 2

                area = main_img.crop((pos_x, pos_y, pos_x + new_logo_w, pos_y + new_logo_h))
                screened = ImageChops.screen(area, resized_logo.convert("RGB"))
                alpha = resized_logo.split()[-1].point(lambda p: int(p * opacity))
                main_img.paste(Image.composite(screened, area, alpha), (pos_x, pos_y))
            except Exception as le:
                logger.warning(f"Error applying logo watermark from {logo_file}: {le}")

        name = contact_name or SettingRepository.get("contact_name", "Đ. Bình") or "Đ. Bình"
        phone = contact_phone or SettingRepository.get("contact_phone", "0375 155 525") or "0375 155 525"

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
                x1 = main_w - margin - box_w
                y1 = main_h - margin - box_h
                x2 = main_w - margin
                y2 = main_h - margin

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
        main_img.save(str(dest_file), "JPEG", quality=92)
        return True
    except Exception as e:
        logger.error(f"Error applying watermark to {source_path}: {e}")
        return False

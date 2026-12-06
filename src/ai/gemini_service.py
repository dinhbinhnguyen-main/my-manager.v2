"""Gemini AI Service for content generation, model discovery, and multimodal image parsing."""

import base64
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.ai.prompt_helper import AIPromptHelper
from src.db.repository import SettingRepository

logger = logging.getLogger(__name__)

DEFAULT_PRIMARY_MODEL = "gemini-3.8-flash"
DEFAULT_VISION_MODEL = "gemini-4-hydrogen"
DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
DEFAULT_BACKUP_CHAIN = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
DEFAULT_REQUEST_TIMEOUT_SEC = 12.0
DEFAULT_LISTING_TEMPERATURE = 0.85

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_MODEL_CACHE_TTL_SEC = 300.0
_UNHEALTHY_COOLDOWN_SEC = 120.0
_FALLBACK_HTTP_STATUSES = {404, 429, 500, 502, 503, 504}
_EXCLUDED_MODEL_SUBSTRINGS = ("tts", "lyria", "robotics", "transcribe", "computer-use")

_RECOMMENDED_MODELS: List[Dict[str, str]] = [
    {"id": "gemini-3.8-flash", "display_name": "Gemini 3.8 Flash", "group": "Gemini 3.x Flash"},
    {"id": "gemini-4-hydrogen", "display_name": "Gemini 4 Hydrogen", "group": "Gemini 4"},
    {"id": "gemini-4-neon", "display_name": "Gemini 4 Neon", "group": "Gemini 4"},
    {"id": "gemini-4-carbon", "display_name": "Gemini 4 Carbon", "group": "Gemini 4"},
    {"id": "gemini-4-argon", "display_name": "Gemini 4 Argon", "group": "Gemini 4"},
    {"id": "gemini-3.5-flash-lite", "display_name": "Gemini 3.5 Flash Lite", "group": "Flash-Lite"},
    {"id": "gemini-3.1-flash-lite", "display_name": "Gemini 3.1 Flash Lite", "group": "Flash-Lite"},
    {"id": "gemini-omni-1.2-flash", "display_name": "Gemini Omni 1.2 Flash", "group": "Multimodal / Image"},
    {"id": "gemini-flash-latest", "display_name": "Gemini Flash Latest", "group": "Rolling Alias"},
    {"id": "gemini-flash-lite-latest", "display_name": "Gemini Flash-Lite Latest", "group": "Rolling Alias"},
]

_LISTING_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "description": {"type": "STRING"},
    },
    "required": ["title", "description"],
}


def normalize_model_name(model_name: Optional[str], default: str = DEFAULT_PRIMARY_MODEL) -> str:
    """Normalizes a Gemini model identifier by stripping whitespace and optional 'models/' prefix."""
    raw = (model_name or "").strip()
    if not raw:
        return default
    if raw.startswith("models/"):
        raw = raw[len("models/"):]
    return raw or default


def categorize_model(model_id: str) -> str:
    """Assigns a human-readable category group to a Gemini model ID."""
    mid = model_id.lower()
    if mid.startswith("gemini-4"):
        return "Gemini 4"
    if "lite" in mid:
        return "Flash-Lite"
    if "image" in mid or "omni" in mid or "nano-banana" in mid:
        return "Multimodal / Image"
    if mid.endswith("-latest"):
        return "Rolling Alias"
    if mid.startswith("gemini-3") and "flash" in mid:
        return "Gemini 3.x Flash"
    if mid.startswith("gemini-3") and "pro" in mid:
        return "Gemini 3.x Pro"
    return "Other"


class GeminiService:
    _models_cache_lock = threading.Lock()
    _models_cache: Dict[str, Any] = {"ts": 0.0, "api_key_tail": "", "items": []}
    _health_lock = threading.Lock()
    _unhealthy_until: Dict[str, float] = {}

    def __init__(self):
        pass

    def _get_setting(self, key: str, default: str = "") -> str:
        try:
            val = SettingRepository.get(key, default)
            return val.strip() if isinstance(val, str) and val.strip() else default
        except Exception:
            return default

    def get_primary_model(self) -> str:
        return normalize_model_name(self._get_setting("gemini_model", DEFAULT_PRIMARY_MODEL), DEFAULT_PRIMARY_MODEL)

    def get_vision_model(self) -> str:
        return normalize_model_name(
            self._get_setting("gemini_vision_model", DEFAULT_VISION_MODEL), DEFAULT_VISION_MODEL
        )

    def get_fallback_model(self) -> str:
        return normalize_model_name(
            self._get_setting("gemini_fallback_model", DEFAULT_FALLBACK_MODEL), DEFAULT_FALLBACK_MODEL
        )

    def get_api_key(self) -> Optional[str]:
        """Retrieves Gemini API Key from settings DB, environment variable, or root .env file."""
        key = self._get_setting("gemini_api_key", "")
        if key:
            return key

        env_key = os.getenv("GEMINI_API_KEY")
        if env_key and env_key.strip():
            return env_key.strip()

        root_env = Path(__file__).resolve().parent.parent.parent / ".env"
        if root_env.exists():
            with open(root_env, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("GEMINI_API_KEY="):
                        val = line.strip().split("=", 1)[1].strip()
                        return val.strip("'\"")
        return None

    def get_models_catalog(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Fetches available generateContent models from Gemini API (cached for 300s).
        Falls back to curated model list if API key is missing or live request fails.
        """
        api_key = self.get_api_key()
        key_tail = api_key[-6:] if api_key else ""
        now = time.monotonic()

        if not force_refresh and api_key:
            with self._models_cache_lock:
                if (
                    self._models_cache["items"]
                    and self._models_cache["api_key_tail"] == key_tail
                    and (now - self._models_cache["ts"]) < _MODEL_CACHE_TTL_SEC
                ):
                    return {
                        "items": list(self._models_cache["items"]),
                        "source": "live_cache",
                        "error": None,
                    }

        if not api_key:
            return {
                "items": list(_RECOMMENDED_MODELS),
                "source": "curated_fallback",
                "error": "GEMINI_API_KEY is not configured.",
            }

        try:
            resp = requests.get(
                f"{_GEMINI_API_BASE}/models",
                params={"key": api_key, "pageSize": 100},
                timeout=15.0,
            )
            if resp.status_code != 200:
                err_msg = f"HTTP {resp.status_code}: {resp.text[:200]}"
                logger.warning(f"Failed to list Gemini models: {err_msg}")
                return {
                    "items": list(_RECOMMENDED_MODELS),
                    "source": "curated_fallback",
                    "error": err_msg,
                }

            raw_models = resp.json().get("models", [])
            items: List[Dict[str, str]] = []
            seen: set[str] = set()
            for m in raw_models:
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                mid = normalize_model_name(m.get("name", ""), default="")
                if not mid or mid in seen:
                    continue
                if any(ex in mid.lower() for ex in _EXCLUDED_MODEL_SUBSTRINGS):
                    continue
                seen.add(mid)
                items.append(
                    {
                        "id": mid,
                        "display_name": m.get("displayName") or mid,
                        "group": categorize_model(mid),
                    }
                )

            with self._models_cache_lock:
                self._models_cache["ts"] = now
                self._models_cache["api_key_tail"] = key_tail
                self._models_cache["items"] = list(items)

            return {"items": items, "source": "live", "error": None}
        except Exception as e:
            logger.warning(f"Error querying Gemini models endpoint: {e}")
            return {
                "items": list(_RECOMMENDED_MODELS),
                "source": "curated_fallback",
                "error": str(e),
            }

    def list_available_models(self, force_refresh: bool = False) -> List[Dict[str, str]]:
        """Returns list of available Gemini models supporting generateContent."""
        return self.get_models_catalog(force_refresh=force_refresh)["items"]

    def _clean_response(self, text: str) -> str:
        """Cleans up markdown fences, quotes, and introductory filler text."""
        if not text:
            return ""

        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text)
        text = text.strip()

        if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
            text = text[1:-1].strip()

        prefixes = [
            r"^dưới đây là[^:\n]*[:\n]*",
            r"^đây là[^:\n]*[:\n]*",
            r"^bài viết thảo luận[^:\n]*[:\n]*",
            r"^bài viết viết lại[^:\n]*[:\n]*",
            r"^đoạn viết lại[^:\n]*[:\n]*",
            r"^gửi bạn[^:\n]*[:\n]*",
        ]
        for p in prefixes:
            text = re.sub(p, "", text, flags=re.IGNORECASE).strip()

        return text

    def _invoke_model(
        self, model_id: str, api_key: str, payload: Dict[str, Any], timeout: float
    ) -> Tuple[Optional[Dict[str, Any]], int, Optional[str]]:
        """Invokes a single Gemini model endpoint. Retries once without responseSchema if HTTP 400."""
        url = f"{_GEMINI_API_BASE}/models/{model_id}:generateContent?key={api_key}"
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
            if resp.status_code == 400 and "responseSchema" in payload.get("generationConfig", {}):
                stripped_payload = dict(payload)
                gen_cfg = dict(payload["generationConfig"])
                gen_cfg.pop("responseSchema", None)
                stripped_payload["generationConfig"] = gen_cfg
                resp = requests.post(url, json=stripped_payload, timeout=timeout)

            if resp.status_code == 200:
                return resp.json(), 200, None
            return None, resp.status_code, f"HTTP {resp.status_code}: {resp.text[:250]}"
        except Exception as e:
            return None, 0, str(e)

    def _build_candidate_chain(
        self, primary_model: str, fallback_model: str, bypass_circuit_breaker: bool = False
    ) -> List[str]:
        """Builds an ordered, deduplicated list of models: primary -> configured fallback(s) -> backup chain."""
        primary = normalize_model_name(primary_model, DEFAULT_PRIMARY_MODEL)
        raw_fallbacks = [
            normalize_model_name(m, "")
            for m in str(fallback_model or "").split(",")
            if m.strip()
        ]
        ordered: List[str] = [primary] + raw_fallbacks + list(DEFAULT_BACKUP_CHAIN)
        deduped: List[str] = []
        for m in ordered:
            if m and m not in deduped:
                deduped.append(m)

        if bypass_circuit_breaker or len(deduped) <= 1:
            return deduped

        now = time.monotonic()
        with self._health_lock:
            healthy = [m for m in deduped if now >= self._unhealthy_until.get(m, 0.0)]
        # Always keep at least the backup chain if all models entered cooldown
        return healthy if healthy else deduped[1:]

    def _generate_with_fallback(
        self,
        primary_model: str,
        fallback_model: str,
        payload: Dict[str, Any],
        timeout: float = DEFAULT_REQUEST_TIMEOUT_SEC,
        bypass_circuit_breaker: bool = False,
    ) -> Tuple[Optional[Dict[str, Any]], str, bool, Optional[str]]:
        """
        Calls `primary_model` and automatically walks the backup model chain on network/timeout
        errors or retryable HTTP codes (404, 429, 500, 502, 503, 504).
        Caches unhealthy models for 120s so batch runs do not repeatedly stall on timeouts.
        Returns: `(response_json, model_used, fallback_triggered, error_message)`
        """
        api_key = self.get_api_key()
        if not api_key:
            return None, primary_model, False, "GEMINI_API_KEY is not set."

        primary = normalize_model_name(primary_model, DEFAULT_PRIMARY_MODEL)
        candidates = self._build_candidate_chain(
            primary, fallback_model, bypass_circuit_breaker=bypass_circuit_breaker
        )
        errors: List[str] = []

        for idx, model_id in enumerate(candidates):
            fallback_triggered = model_id != primary
            data, status_code, err = self._invoke_model(model_id, api_key, payload, timeout=timeout)
            if data is not None:
                with self._health_lock:
                    self._unhealthy_until.pop(model_id, None)
                return data, model_id, fallback_triggered, None

            errors.append(f"{model_id}: {err}")
            retryable = status_code == 0 or status_code in _FALLBACK_HTTP_STATUSES
            if not retryable:
                logger.error(f"Gemini API call to '{model_id}' failed: {err}")
                return None, model_id, fallback_triggered, err

            with self._health_lock:
                self._unhealthy_until[model_id] = time.monotonic() + _UNHEALTHY_COOLDOWN_SEC
            if idx + 1 < len(candidates):
                logger.warning(
                    f"Model '{model_id}' failed ({err}); falling back to '{candidates[idx + 1]}'..."
                )

        combined_err = " | ".join(errors) if errors else "All Gemini models failed."
        logger.error(combined_err)
        return None, candidates[-1], len(candidates) > 1 or candidates[0] != primary, combined_err

    def _parse_listing_json_text(
        self, gen_text: str, fallback_title: str, fallback_desc: str
    ) -> Tuple[str, str]:
        """Extracts and validates (title, description) from Gemini response text with safe fallbacks."""
        ai_title = ""
        ai_desc = ""

        cleaned_text = re.sub(r"^```(?:json)?\s*", "", gen_text, flags=re.IGNORECASE)
        cleaned_text = re.sub(r"\s*```$", "", cleaned_text).strip()

        parsed_json = None
        try:
            parsed_json = json.loads(cleaned_text, strict=False)
        except Exception:
            json_match = re.search(r"\{[\s\S]*\}", gen_text)
            if json_match:
                try:
                    parsed_json = json.loads(json_match.group(0), strict=False)
                except Exception as parse_err:
                    logger.warning(f"Could not parse JSON from Gemini response: {parse_err}")

        if isinstance(parsed_json, dict):
            ai_title = str(parsed_json.get("title", "")).strip()
            ai_desc = str(parsed_json.get("description", "")).strip()

        if not ai_title or not ai_desc:
            t_match = re.search(r'"title"\s*:\s*"([^"\\]*(?:\\.[^"\\]*)*)"', gen_text, re.IGNORECASE)
            if not t_match:
                t_match = re.search(r'"title"\s*:\s*"([^"\n\r]+)"', gen_text, re.IGNORECASE)
            if t_match and not ai_title:
                ai_title = t_match.group(1).strip()

            d_match = re.search(r'"description"\s*:\s*"([\s\S]*?)(?:"\s*\}|"$)', gen_text, re.IGNORECASE)
            if d_match and not ai_desc:
                ai_desc = d_match.group(1).strip()
                ai_desc = ai_desc.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")

        if not ai_title or not ai_desc:
            valid_lines = []
            for line in gen_text.splitlines():
                ln = line.strip()
                if not ln or ln.startswith("```") or ln in ("{", "}", "[", "]"):
                    continue
                ln = re.sub(r'^"?(?:title|description)"?\s*:\s*"?', "", ln, flags=re.IGNORECASE)
                ln = re.sub(r'"?,?$', "", ln).strip()
                if ln:
                    valid_lines.append(ln)

            if not ai_title and valid_lines:
                ai_title = valid_lines[0]
                valid_lines = valid_lines[1:]
            if not ai_desc and valid_lines:
                ai_desc = "\n".join(valid_lines)

        def _is_invalid_title(val: str) -> bool:
            if not val or len(val.strip()) < 5:
                return True
            val_lower = val.strip().lower()
            return val_lower.startswith("```") or val_lower in ("{", "}", "json", "```json")

        if _is_invalid_title(ai_title):
            logger.warning(f"Extracted title '{ai_title}' is invalid. Using fallback title.")
            ai_title = fallback_title
        else:
            ai_title = ai_title[:90].strip()

        if not ai_desc or ai_desc.strip().startswith("```") or ai_desc.strip() in ("{", "}"):
            logger.warning("Extracted description is empty or invalid. Using fallback description.")
            ai_desc = fallback_desc
        else:
            ai_desc = self._clean_response(ai_desc)

        return ai_title, ai_desc

    def rewrite_real_estate_listing_with_meta(
        self,
        title: Optional[str] = None,
        description: Optional[str] = None,
        is_rental: bool = False,
        *,
        raw_title: Optional[str] = None,
        raw_description: Optional[str] = None,
        product_info: Optional[Dict[str, Any]] = None,
        account_uid: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Tuple[str, str, Dict[str, Any]]:
        """
        Rewrites both real estate Title (<= 90 chars) and Description using configured Gemini model
        with automatic fallback, returning `(new_title, new_description, meta)`.
        """
        eff_title = (title if title is not None else raw_title) or ""
        eff_desc = (description if description is not None else raw_description) or ""
        if not eff_title and product_info:
            eff_title = str(product_info.get("title") or "")
        if not eff_desc and product_info:
            eff_desc = str(product_info.get("description") or "")

        fallback_title = eff_title[:90]
        fallback_desc = eff_desc
        primary_model = normalize_model_name(model_override, self.get_primary_model())
        fallback_model = self.get_fallback_model()

        started = time.monotonic()
        api_key = self.get_api_key()
        if not api_key:
            logger.warning("GEMINI_API_KEY is not set. Returning raw title and description.")
            return fallback_title, fallback_desc, {
                "ok": False,
                "model_used": primary_model,
                "fallback_triggered": False,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "error": "GEMINI_API_KEY is not configured.",
            }

        prompt = AIPromptHelper.build_real_estate_listing_prompt(
            eff_title, eff_desc, is_rental=is_rental, account_uid=account_uid
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": DEFAULT_LISTING_TEMPERATURE,
                "topP": 0.95,
                "topK": 40,
                "responseMimeType": "application/json",
                "responseSchema": _LISTING_RESPONSE_SCHEMA,
            },
        }

        logger.info(f"Sending prompt to '{primary_model}' for listing rewrite (title + description)...")
        data, model_used, fallback_triggered, err = self._generate_with_fallback(
            primary_model=primary_model,
            fallback_model=fallback_model,
            payload=payload,
            timeout=DEFAULT_REQUEST_TIMEOUT_SEC,
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        if data is None:
            return fallback_title, fallback_desc, {
                "ok": False,
                "model_used": model_used,
                "fallback_triggered": fallback_triggered,
                "latency_ms": latency_ms,
                "error": err or "Empty response from Gemini API.",
            }

        candidates = data.get("candidates", [])
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            if parts:
                gen_text = parts[0].get("text", "").strip()
                ai_title, ai_desc = self._parse_listing_json_text(gen_text, fallback_title, fallback_desc)
                logger.info(
                    f"Gemini listing rewrite succeeded via '{model_used}' in {latency_ms}ms! "
                    f"Title ({len(ai_title)} chars): '{ai_title}'"
                )
                return ai_title, ai_desc, {
                    "ok": True,
                    "model_used": model_used,
                    "fallback_triggered": fallback_triggered,
                    "latency_ms": latency_ms,
                    "error": None,
                }

        return fallback_title, fallback_desc, {
            "ok": False,
            "model_used": model_used,
            "fallback_triggered": fallback_triggered,
            "latency_ms": latency_ms,
            "error": "No candidates returned by Gemini API.",
        }

    def rewrite_real_estate_listing(
        self,
        title: Optional[str] = None,
        description: Optional[str] = None,
        is_rental: bool = False,
        *,
        raw_title: Optional[str] = None,
        raw_description: Optional[str] = None,
        product_info: Optional[Dict[str, Any]] = None,
        account_uid: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Calls Gemini API to rewrite both raw real estate Title (max 90 chars) and Description."""
        new_title, new_desc, _ = self.rewrite_real_estate_listing_with_meta(
            title=title,
            description=description,
            is_rental=is_rental,
            raw_title=raw_title,
            raw_description=raw_description,
            product_info=product_info,
            account_uid=account_uid,
            model_override=model_override,
        )
        return new_title, new_desc

    def rewrite_real_estate_post(
        self,
        title: str,
        description: str,
        is_rental: bool = False,
        account_uid: Optional[str] = None,
    ) -> str:
        """Calls Gemini API to rewrite raw real estate post into SEO-optimized, policy-compliant post."""
        _, desc = self.rewrite_real_estate_listing(
            title, description, is_rental=is_rental, account_uid=account_uid
        )
        return desc

    def generate_discussion_from_image(
        self,
        image_path: str,
        custom_prompt: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> str:
        """Calls Gemini Multimodal API to generate a post based on image content."""
        api_key = self.get_api_key()
        if not api_key:
            logger.warning("GEMINI_API_KEY is not set.")
            return "Thảo luận bài viết bất động sản."

        if not os.path.exists(image_path):
            logger.error(f"Image not found at path: {image_path}")
            return "Thảo luận bài viết bất động sản."

        with open(image_path, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode("utf-8")

        mime_type = "image/png" if image_path.lower().endswith(".png") else "image/jpeg"
        prompt = custom_prompt or (
            "Viết bài thảo luận Facebook ngắn gọn, tự nhiên bằng tiếng Việt theo hình ảnh BĐS này. "
            "Văn phong gần gũi, thoáng mắt, không hashtag quá 3 từ, không quảng cáo sáo rỗng."
        )

        vision_model = normalize_model_name(model_override, self.get_vision_model())
        fallback_model = self.get_fallback_model()
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": mime_type, "data": img_b64}},
                    ]
                }
            ],
            "generationConfig": {"temperature": 1.0},
        }

        data, _model_used, _fb, _err = self._generate_with_fallback(
            primary_model=vision_model,
            fallback_model=fallback_model,
            payload=payload,
            timeout=30.0,
        )
        if data:
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                    return self._clean_response(parts[0].get("text", ""))

        return "Thảo luận bài viết bất động sản."

    def test_connection(
        self,
        model_override: Optional[str] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        is_rental: bool = True,
    ) -> Dict[str, Any]:
        """Tests Gemini API connectivity and latency with a short sample real-estate listing."""
        sample_title = title or "Nhà phố 2 mặt tiền đường Nguyễn Văn Trỗi, Đà Lạt"
        sample_desc = description or (
            "Nhà phố 1 trệt 2 lầu, diện tích 75m2, 3 phòng ngủ, 3 WC, full nội thất gỗ, "
            "hẻm ô tô 5m gần trung tâm Đà Lạt. Giá thuê 18 triệu/tháng."
        )
        new_title, new_desc, meta = self.rewrite_real_estate_listing_with_meta(
            title=sample_title,
            description=sample_desc,
            is_rental=is_rental,
            model_override=model_override,
        )
        return {
            "ok": meta["ok"],
            "model_used": meta["model_used"],
            "fallback_triggered": meta["fallback_triggered"],
            "latency_ms": meta["latency_ms"],
            "sample_title": new_title,
            "sample_description": new_desc,
            "error": meta["error"],
        }

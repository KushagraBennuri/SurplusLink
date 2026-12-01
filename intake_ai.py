"""Direct Google Gemini food intake parser with 8s timeout and offline smart keyword fallback."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import json
import os
import re
from typing import Any

TIMEOUT_SECONDS = 8
GEMINI_MODEL = "gemini-4-hydrogen"

SYSTEM_PROMPT = (
    "You extract surplus cooked food donation details for Mysuru hotels, canteens, and caterers. "
    "Return ONLY valid JSON matching these exact keys: "
    '{"food_name": string, "is_veg": boolean, "quantity": integer, "safe_hours": number}. '
    "Estimate realistic meal portions if given boxes/trays/kg (e.g., 1 box = 1 meal, 1 tray ~ 20 meals, 1 kg ~ 4 meals) "
    "and realistic safe_hours for cooked Indian food (typically 2 to 5 hours). "
    "Never certify food safety—the human donor always reviews and confirms."
)

NON_VEG_KEYWORDS = ("chicken", "mutton", "fish", "egg", "prawn", "non-veg", "non veg", "meat")


def _get_secret(key: str) -> str:
    """Read secret from Streamlit secrets first, then environment variables."""
    try:
        import streamlit as st

        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return os.getenv(key, "").strip()


def _normalize_payload(raw: dict[str, Any], source: str, message: str) -> dict[str, Any]:
    """Validate and normalize extracted JSON into the app's strict intake contract."""
    food_name = str(raw.get("food_name") or raw.get("food_item") or "").strip()
    is_veg_val = raw.get("is_veg", True)
    if isinstance(is_veg_val, str):
        is_veg = is_veg_val.strip().lower() in ("true", "1", "yes", "veg", "vegetarian")
    else:
        is_veg = bool(is_veg_val)

    try:
        quantity = max(1, min(500, int(float(raw.get("quantity", 40)))))
    except (TypeError, ValueError):
        quantity = 40

    try:
        safe_hours = max(0.5, min(12.0, float(raw.get("safe_hours", 4.0))))
    except (TypeError, ValueError):
        safe_hours = 4.0

    return {
        "ok": bool(food_name),
        "food_name": food_name,
        "is_veg": is_veg,
        "quantity": quantity,
        "safe_hours": safe_hours,
        "source": source,
        "message": message,
    }


def _local_keyword_parse(text: str) -> dict[str, Any] | None:
    """Offline fallback parser extracting dish, veg flag, quantity, and safe hours from text."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None

    lower = cleaned.lower()
    is_veg = not any(kw in lower for kw in NON_VEG_KEYWORDS)

    hours_match = re.search(
        r"safe(?:\s+for)?\s+(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b",
        lower,
    )
    if not hours_match:
        hours_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hr|hrs|hour|hours)\b", lower)
    safe_hours = float(hours_match.group(1)) if hours_match else 4.0
    safe_hours = max(0.5, min(12.0, safe_hours))

    qty_match = re.search(
        r"\b(\d+)\s*(?:boxes|box|plates|plate|portions|portion|servings|serving|meals|meal|packs|pack|kg|trays|tray)?\b",
        lower,
    )
    raw_num = int(qty_match.group(1)) if qty_match else 40
    if qty_match and "tray" in lower:
        quantity = raw_num * 20
    elif qty_match and "kg" in lower:
        quantity = raw_num * 4
    else:
        quantity = raw_num
    quantity = max(1, min(500, quantity))

    dish_match = re.search(
        r"(?:plates|boxes|portions|servings|meals|packs|trays|kg)\s+of\s+([a-zA-Z&\s]+?)(?:,|ready|left|from|safe|cooked|\bat\b|$)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if dish_match:
        food_name = dish_match.group(1).strip(" .,-")
    else:
        stripped = re.sub(r"^(?:we have|about|around)?\s*\d+\s*", "", cleaned, flags=re.IGNORECASE)
        stripped = re.split(r",|safe\s+for|cooked\s+|ready\s+now|\s+at\s+|\s+from\s+", stripped, flags=re.IGNORECASE)[0]
        food_name = stripped.strip(" .,-")

    if not food_name:
        food_name = "Cooked Surplus Meal"
    else:
        food_name = " ".join(w.capitalize() if w.lower() not in ("and", "&", "of") else w for w in food_name.split())

    return {
        "food_name": food_name,
        "is_veg": is_veg,
        "quantity": quantity,
        "safe_hours": safe_hours,
    }


def _call_gemini_direct(
    api_key: str,
    text: str,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """Call Google Gemini directly via google-genai SDK to parse text or food photo."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    parts: list[Any] = [
        types.Part.from_text(
            text=f"Extract surplus food details from this donor note:\n{text or 'See attached food photo.'}"
        )
    ]
    if image_bytes:
        parts.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=parts,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "food_name": types.Schema(type=types.Type.STRING),
                    "is_veg": types.Schema(type=types.Type.BOOLEAN),
                    "quantity": types.Schema(type=types.Type.INTEGER),
                    "safe_hours": types.Schema(type=types.Type.NUMBER),
                },
                required=["food_name", "is_veg", "quantity", "safe_hours"],
            ),
        ),
    )
    parsed = json.loads((response.text or "{}").strip())
    if not isinstance(parsed, dict):
        raise ValueError("Gemini returned non-object JSON.")
    return parsed


def parse_surplus_intake(
    text: str,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """Parse donor text/photo via Google Gemini (8s timeout), local fallback, or manual entry."""
    cleaned_text = (text or "").strip()
    if not cleaned_text and not image_bytes:
        return {
            "ok": False,
            "food_name": "",
            "is_veg": True,
            "quantity": 40,
            "safe_hours": 4.0,
            "source": "manual_fallback",
            "message": "Enter a food description or upload a photo, or complete the manual form below.",
        }

    gemini_key = _get_secret("GEMINI_API_KEY")
    if gemini_key and "YOUR_GEMINI" not in gemini_key and "MY_GEMINI" not in gemini_key:
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    _call_gemini_direct,
                    gemini_key,
                    cleaned_text,
                    image_bytes,
                    image_mime,
                )
                gemini_data = future.result(timeout=TIMEOUT_SECONDS)

            return _normalize_payload(
                gemini_data,
                source="gemini_direct",
                message="Auto-filled via Google Gemini. Review details and confirm FSSAI safety below.",
            )
        except FuturesTimeoutError:
            local = _local_keyword_parse(cleaned_text)
            if local:
                return _normalize_payload(
                    local,
                    source="local_fallback",
                    message="Gemini timed out (>8s) — auto-filled via offline fallback parser. Review and confirm safety below.",
                )
            return {
                "ok": False,
                "food_name": "",
                "is_veg": True,
                "quantity": 40,
                "safe_hours": 4.0,
                "source": "manual_fallback",
                "message": "Gemini timed out (>8s). Complete the manual confirmation form below.",
            }
        except Exception as exc:
            local = _local_keyword_parse(cleaned_text)
            if local:
                return _normalize_payload(
                    local,
                    source="local_fallback",
                    message=f"Gemini unavailable ({exc}) — auto-filled via offline fallback parser. Review and confirm safety below.",
                )
            return {
                "ok": False,
                "food_name": "",
                "is_veg": True,
                "quantity": 40,
                "safe_hours": 4.0,
                "source": "manual_fallback",
                "message": f"Gemini error: {exc}. Complete the manual confirmation form below.",
            }

    local = _local_keyword_parse(cleaned_text)
    if local:
        return _normalize_payload(
            local,
            source="local_fallback",
            message="Gemini API key not configured — auto-filled via offline smart fallback. Review and confirm safety below.",
        )

    return {
        "ok": False,
        "food_name": "",
        "is_veg": True,
        "quantity": 40,
        "safe_hours": 4.0,
        "source": "manual_fallback",
        "message": "Photo-only upload requires GEMINI_API_KEY in secrets. Complete the manual form below.",
    }

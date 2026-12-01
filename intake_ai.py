"""Direct Google Gemini food intake parser (English, Kannada & Kanglish) with 8s timeout and offline fallback."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import json
import os
import re
from typing import Any

TIMEOUT_SECONDS = 8
GEMINI_MODEL = "gemini-4-hydrogen"

KANNADA_SAMPLE_NOTE = (
    "ನಮ್ಮ ಹೋಟೆಲ್‌ನಲ್ಲಿ 60 ಊಟ ಬಿಸಿ ಬಿಸಿ ಬಿಸಿಬೇಳೆ ಬಾತ್ ಮತ್ತು ಅನ್ನ ಸಾಂಬಾರ್ ಇದೆ, 3 ಗಂಟೆ ಸುರಕ್ಷಿತ"
)

SYSTEM_PROMPT = (
    "You extract surplus cooked food donation details for Mysuru hotels, canteens, and caterers. "
    "Inputs may be in English, Kannada script (ಕನ್ನಡ), or Kanglish (romanized Kannada), plus optional food photos. "
    "Always translate and normalize food_name into clear, natural English (e.g., 'Bisi Bele Bath & Rice Sambar'). "
    "Return ONLY valid JSON matching these exact keys: "
    '{"food_name": string, "is_veg": boolean, "quantity": integer, "safe_hours": number}. '
    "Estimate realistic meal portions if given boxes/trays/kg/oota (e.g., 1 box/oota = 1 meal, 1 tray ~ 20 meals, 1 kg ~ 4 meals) "
    "and realistic safe_hours for cooked Indian food (typically 2 to 5 hours). "
    "Never certify food safety—the human donor always reviews and confirms."
)

NON_VEG_KEYWORDS = (
    "chicken",
    "mutton",
    "fish",
    "egg",
    "prawn",
    "non-veg",
    "non veg",
    "nonveg",
    "meat",
    "koli",
    "motte",
    "meenu",
    "ಚಿಕನ್",
    "ಮಟನ್",
    "ಮೀನು",
    "ಮೊಟ್ಟೆ",
    "ಮಾಂಸ",
    "ಕೋಳಿ",
    "ನಾನ್ ವೆಜ್",
    "ನಾನ್-ವೆಜ್",
)

KANNADA_DIGITS = str.maketrans("೦೧೨೩೪೫೬೭೮೯", "0123456789")

KANNADA_DISH_GLOSSARY: tuple[tuple[str, str, bool], ...] = (
    ("ಚಿಕನ್ ಬಿರಿಯಾನಿ", "Chicken Biryani", False),
    ("ಮಟನ್ ಬಿರಿಯಾನಿ", "Mutton Biryani", False),
    ("ಮೊಟ್ಟೆ", "Egg Curry & Rice", False),
    ("ಬಿಸಿಬೇಳೆ ಬಾತ್", "Bisi Bele Bath", True),
    ("ಅನ್ನ ಸಾಂಬಾರ್", "Steamed Rice & Sambar", True),
    ("ಮೊಸರನ್ನ", "Curd Rice", True),
    ("ಪಲಾವ್", "Vegetable Pulao", True),
    ("ಚಿತ್ರಾನ್ನ", "Lemon Rice (Chitranna)", True),
    ("ಪುಳಿಯೋಗರೆ", "Tamarind Rice (Puliyogare)", True),
    ("ಇಡ್ಲಿ", "Idli & Sambar", True),
    ("ದೋಸೆ", "Masala Dosa & Sambar", True),
    ("ಚಪಾತಿ", "Chapati & Veg Kurma", True),
    ("ಪೂರಿ", "Poori & Potato Sagu", True),
    ("ಪಾಯಸ", "Sweet Payasa", True),
    ("ರಸಂ", "Rice & Rasam", True),
    ("ಊಟ", "South Indian Veg Meals", True),
)


def _get_secret(key: str) -> str:
    """Read secret from Streamlit secrets first, then environment variables."""
    try:
        import streamlit as st

        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return os.getenv(key, "").strip()


def _detect_input_language(text: str) -> str:
    """Detect whether the donor note contains Kannada script or romanized Kanglish."""
    if any("\u0c80" <= ch <= "\u0cff" for ch in text):
        return "Kannada"
    lower = text.lower()
    if any(tok in lower for tok in ("oota", "gante", "anna", "bisi bele", "chitranna", "mosaranna", "koli")):
        return "Kanglish / English"
    return "English"


def _normalize_payload(
    raw: dict[str, Any],
    source: str,
    message: str,
    detected_language: str = "English",
) -> dict[str, Any]:
    """Validate and normalize extracted JSON into the app's strict intake contract."""
    food_name = str(raw.get("food_name") or raw.get("food_item") or "").strip()
    is_veg_val = raw.get("is_veg", True)
    if isinstance(is_veg_val, str):
        is_veg = is_veg_val.strip().lower() in ("true", "1", "yes", "veg", "vegetarian")
    else:
        is_veg = bool(is_veg_val)

    try:
        quantity = max(1, min(600, int(float(raw.get("quantity", 40)))))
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
        "detected_language": detected_language,
        "source": source,
        "message": message,
    }


def _local_keyword_parse(text: str) -> dict[str, Any] | None:
    """Offline fallback parser extracting dish, veg flag, quantity, and safe hours from English/Kannada/Kanglish."""
    cleaned = (text or "").strip().translate(KANNADA_DIGITS)
    if not cleaned:
        return None

    lower = cleaned.lower()
    is_veg = not any(kw in lower or kw in cleaned for kw in NON_VEG_KEYWORDS)

    # Hours extraction (English, Kanglish 'gante', Kannada 'ಗಂಟೆ')
    hours_match = re.search(
        r"(?:safe(?:\s+for)?\s+)?(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours|gante|ಗಂಟೆ)\b",
        lower,
    )
    if not hours_match:
        hours_match = re.search(r"(\d+(?:\.\d+)?)\s*ಗಂಟೆ", cleaned)
    safe_hours = float(hours_match.group(1)) if hours_match else 4.0
    safe_hours = max(0.5, min(12.0, safe_hours))

    # Quantity extraction (avoid picking the safe-hours number if it appears after quantity)
    qty_match = re.search(
        r"(\d+)\s*(?:boxes|box|plates|plate|portions|portion|servings|serving|meals|meal|packs|pack|kg|trays|tray|oota|ಊಟ|ಪ್ಲೇಟ್|ಬಾಕ್ಸ್)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not qty_match:
        # Pick first integer not immediately followed by hours/gante
        for m in re.finditer(r"\b(\d+)\b", cleaned):
            after = cleaned[m.end() : m.end() + 12].lower()
            if not re.match(r"\s*(?:h|hr|hrs|hour|hours|gante|ಗಂಟೆ)", after):
                qty_match = m
                break
    raw_num = int(qty_match.group(1)) if qty_match else 40
    if qty_match and ("tray" in lower or "ಟ್ರೇ" in cleaned):
        quantity = raw_num * 20
    elif qty_match and ("kg" in lower or "ಕೆಜಿ" in cleaned):
        quantity = raw_num * 4
    else:
        quantity = raw_num
    quantity = max(1, min(600, quantity))

    # Kannada glossary matching (can combine up to 2 dishes cleanly)
    matched_dishes: list[str] = []
    for kn_term, en_label, dish_veg in KANNADA_DISH_GLOSSARY:
        if kn_term in cleaned:
            if kn_term == "ಊಟ" and matched_dishes:
                continue
            if en_label not in matched_dishes:
                matched_dishes.append(en_label)
            if not dish_veg:
                is_veg = False
    if matched_dishes:
        food_name = " & ".join(matched_dishes[:2])
    else:
        dish_match = re.search(
            r"(?:plates|boxes|portions|servings|meals|packs|trays|kg|oota)\s+(?:of\s+)?([a-zA-Z&\s]+?)(?:,|ready|left|from|safe|cooked|\bat\b|\d|$)",
            cleaned,
            flags=re.IGNORECASE,
        )
        if dish_match and dish_match.group(1).strip(" .,-"):
            food_name = dish_match.group(1).strip(" .,-")
        else:
            stripped = re.sub(
                r"^(?:we have|about|around|namdu|namma)?\s*\d+\s*(?:plates|boxes|portions|meals|oota)?\s*(?:of\s+)?",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            stripped = re.split(
                r",|safe\s+for|cooked\s+|ready\s+now|\s+at\s+|\s+from\s+|\d+\s*(?:hr|hrs|hour|hours|gante|ಗಂಟೆ)",
                stripped,
                flags=re.IGNORECASE,
            )[0]
            food_name = stripped.strip(" .,-")

        if not food_name or any("\u0c80" <= ch <= "\u0cff" for ch in food_name):
            food_name = "Cooked Mysuru Surplus Meal" if is_veg else "Cooked Non-Veg Surplus Meal"
        else:
            food_name = " ".join(
                w.capitalize() if w.lower() not in ("and", "&", "of") else w for w in food_name.split()
            )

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
    """Call Google Gemini directly via google-genai SDK to parse English/Kannada text or food photo."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    parts: list[Any] = [
        types.Part.from_text(
            text=f"Extract surplus food details from this Mysuru donor note (English/Kannada/Kanglish):\n{text or 'See attached food photo.'}"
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
    """Parse donor text/photo (English, Kannada, or Kanglish) via Gemini (8s timeout) or offline parser."""
    cleaned_text = (text or "").strip()
    detected_lang = _detect_input_language(cleaned_text) if cleaned_text else "Photo"
    if not cleaned_text and not image_bytes:
        return {
            "ok": False,
            "food_name": "",
            "is_veg": True,
            "quantity": 40,
            "safe_hours": 4.0,
            "detected_language": "None",
            "source": "manual_fallback",
            "message": "Enter a food description (English or Kannada) or upload a photo, or complete the form below.",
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
                detected_language=detected_lang,
                message=f"Auto-filled via Google Gemini ({detected_lang} intake). Review details and confirm FSSAI safety below.",
            )
        except FuturesTimeoutError:
            local = _local_keyword_parse(cleaned_text)
            if local:
                return _normalize_payload(
                    local,
                    source="local_fallback",
                    detected_language=detected_lang,
                    message=f"Gemini timed out (>8s) — auto-filled via offline {detected_lang} fallback parser. Review and confirm safety below.",
                )
            return {
                "ok": False,
                "food_name": "",
                "is_veg": True,
                "quantity": 40,
                "safe_hours": 4.0,
                "detected_language": detected_lang,
                "source": "manual_fallback",
                "message": "Gemini timed out (>8s). Complete the manual confirmation form below.",
            }
        except Exception as exc:
            local = _local_keyword_parse(cleaned_text)
            if local:
                return _normalize_payload(
                    local,
                    source="local_fallback",
                    detected_language=detected_lang,
                    message=f"Gemini unavailable ({exc}) — auto-filled via offline {detected_lang} fallback parser. Review and confirm safety below.",
                )
            return {
                "ok": False,
                "food_name": "",
                "is_veg": True,
                "quantity": 40,
                "safe_hours": 4.0,
                "detected_language": detected_lang,
                "source": "manual_fallback",
                "message": f"Gemini error: {exc}. Complete the manual confirmation form below.",
            }

    local = _local_keyword_parse(cleaned_text)
    if local:
        return _normalize_payload(
            local,
            source="local_fallback",
            detected_language=detected_lang,
            message=f"Gemini API key not configured — auto-filled via offline {detected_lang} smart parser. Review and confirm safety below.",
        )

    return {
        "ok": False,
        "food_name": "",
        "is_veg": True,
        "quantity": 40,
        "safe_hours": 4.0,
        "detected_language": detected_lang,
        "source": "manual_fallback",
        "message": "Photo-only upload requires GEMINI_API_KEY in secrets. Complete the manual form below.",
    }

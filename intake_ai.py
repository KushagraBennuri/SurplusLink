"""Direct Google Gemini food intake parser, Kannada/English voice-to-text transcription,
strict gibberish food-name blocker with AI suggestions, dish-aware expiry advisor,
and multimodal photo/container portion estimation (with 8s timeout and offline fallbacks).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import json
import os
import re
from typing import Any

TIMEOUT_SECONDS = 8
GEMINI_MODEL = "gemini-4-hydrogen"
GEMINI_TRANSCRIBE_MODEL = "gemini-3.5-transcribe"

KANNADA_SAMPLE_NOTE = (
    "ನಮ್ಮ ಹೋಟೆಲ್‌ನಲ್ಲಿ 60 ಊಟ ಬಿಸಿ ಬಿಸಿ ಬಿಸಿಬೇಳೆ ಬಾತ್ ಮತ್ತು ಅನ್ನ ಸಾಂಬಾರ್ ಇದೆ, 3 ಗಂಟೆ ಸುರಕ್ಷಿತ"
)

SYSTEM_PROMPT = (
    "You extract surplus food donation details for Mysuru hotels, canteens, caterers, and grocery donors. "
    "Inputs may be in English, Kannada script (ಕನ್ನಡ), or Kanglish (romanized Kannada), plus optional food photos. "
    "Always translate and normalize food_name into clear, natural English (e.g., 'Bisi Bele Bath & Rice Sambar' or 'Sealed Sona Masoori Rice Bags'). "
    "Return ONLY valid JSON matching these exact keys: "
    '{"food_name": string, "is_veg": boolean, "quantity": integer, "safe_hours": number, "perishability_type": "perishable" | "non_perishable"}. '
    "Use 'non_perishable' for sealed packaged dry goods, raw rice/grains, dal, biscuits, canned goods, tetra-pack milk/juice, or dry rations. "
    "Use 'perishable' for freshly cooked meals, curries, rice dishes, sweets, dairy, or cut produce. "
    "Estimate realistic meal portions if given boxes/trays/kg/oota (e.g., 1 box/oota = 1 meal, 1 catering tray ~ 20 meals, 1 kg cooked ~ 4 meals, 1 kg raw rice/dal ~ 8 portions) "
    "and realistic safe_hours (2 to 6 hours for perishable cooked food; 24 to 72 hours for non-perishable sealed goods). "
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

NON_PERISHABLE_KEYWORDS = (
    "non-perishable",
    "non perishable",
    "dry ration",
    "dry goods",
    "sealed",
    "packaged",
    "biscuit",
    "biscuits",
    "cookies",
    "rusk",
    "atta",
    "wheat flour",
    "maida",
    "rava",
    "sooji",
    "raw rice",
    "rice bag",
    "sona masoori",
    "toor dal",
    "moong dal",
    "lentils",
    "pulses",
    "grains",
    "oats",
    "poha",
    "vermicelli",
    "noodles",
    "pasta",
    "canned",
    "tin",
    "tetra pack",
    "tetra-pack",
    "cooking oil",
    "sugar",
    "jaggery",
    "peanut",
    "chikki",
    "dry snacks",
    "mixture",
    "ಅಕ್ಕಿ",
    "ಬೇಳೆ",
    "ಪ್ಯಾಕೆಟ್",
    "ಬಿಸ್ಕತ್ತು",
    "ಒಣ ಧಾನ್ಯ",
)

KANNADA_DIGITS = str.maketrans("೦೧೨೩೪೫೬೭೮೯", "0123456789")

KANNADA_DISH_GLOSSARY: tuple[tuple[str, str, bool, str], ...] = (
    ("ಚಿಕನ್ ಬಿರಿಯಾನಿ", "Chicken Biryani", False, "perishable"),
    ("ಮಟನ್ ಬಿರಿಯಾನಿ", "Mutton Biryani", False, "perishable"),
    ("ಮೊಟ್ಟೆ", "Egg Curry & Rice", False, "perishable"),
    ("ಬಿಸಿಬೇಳೆ ಬಾತ್", "Bisi Bele Bath", True, "perishable"),
    ("ಅನ್ನ ಸಾಂಬಾರ್", "Steamed Rice & Sambar", True, "perishable"),
    ("ಮೊಸರನ್ನ", "Curd Rice", True, "perishable"),
    ("ಪಲಾವ್", "Vegetable Pulao", True, "perishable"),
    ("ಚಿತ್ರಾನ್ನ", "Lemon Rice (Chitranna)", True, "perishable"),
    ("ಪುಳಿಯೋಗರೆ", "Tamarind Rice (Puliyogare)", True, "perishable"),
    ("ಇಡ್ಲಿ", "Idli & Sambar", True, "perishable"),
    ("ದೋಸೆ", "Masala Dosa & Sambar", True, "perishable"),
    ("ಚಪಾತಿ", "Chapati & Veg Kurma", True, "perishable"),
    ("ಪೂರಿ", "Poori & Potato Sagu", True, "perishable"),
    ("ಪಾಯಸ", "Sweet Payasa", True, "perishable"),
    ("ರಸಂ", "Rice & Rasam", True, "perishable"),
    ("ಅಕ್ಕಿ", "Sealed Sona Masoori Rice Bags", True, "non_perishable"),
    ("ಬೇಳೆ", "Packaged Toor Dal & Dry Rations", True, "non_perishable"),
    ("ಬಿಸ್ಕತ್ತು", "Sealed Biscuit & Rusk Packs", True, "non_perishable"),
    ("ಊಟ", "South Indian Veg Meals", True, "perishable"),
)

# Canonical Mysuru / Indian food vocabulary for fast offline validation and suggestions
KNOWN_PERISHABLE_DISHES: tuple[str, ...] = (
    "Bisi Bele Bath",
    "Vegetable Pulao & Kurma",
    "Steamed Rice & Sambar",
    "Curd Rice & Pickle",
    "Lemon Rice (Chitranna)",
    "Tamarind Rice (Puliyogare)",
    "Masala Dosa & Sambar",
    "Idli Vada & Coconut Chutney",
    "Chapati & Veg Kurma",
    "Paneer Butter Masala & Naan",
    "Dal Tadka & Jeera Rice",
    "Poori & Potato Sagu",
    "Khara Bath & Kesari Bath",
    "Ragi Mudde & Bassaru",
    "Mysore Pak & Sweets",
    "Chicken Biryani",
    "Mutton Biryani",
    "Egg Fried Rice & Curry",
    "Tomato Bath & Raita",
    "Vegetable Biryani & Raita",
    "Cooked Veg Meals",
)

KNOWN_NON_PERISHABLE_ITEMS: tuple[str, ...] = (
    "Sealed Sona Masoori Rice Bags",
    "Packaged Toor Dal & Pulses",
    "Sealed Whole Wheat Atta & Rava Packs",
    "Sealed Biscuit & Rusk Cartons",
    "Unopened Tetra-Pack Milk & Energy Drinks",
    "Dry Poha, Oats & Breakfast Packs",
    "Sealed Groundnut Chikki & Dry Snacks",
    "Packaged Cooking Oil & Dry Ration Kits",
    "Canned Chickpeas & Dry Lentil Packs",
)

FOOD_WORD_LEXICON: frozenset[str] = frozenset(
    {
        "rice", "pulao", "pulav", "biryani", "biriyani", "bath", "bisi", "bele", "sambar", "rasam",
        "curd", "mosaranna", "chitranna", "puliyogare", "lemon", "tamarind", "tomato", "pongal",
        "idli", "idly", "dosa", "dose", "vada", "wada", "upma", "uppittu", "khara", "kesari",
        "chapati", "chapathi", "roti", "naan", "parotta", "paratha", "poori", "puri", "phulka",
        "dal", "dhal", "tadka", "fry", "curry", "kurma", "korma", "sagu", "palya", "sabzi", "subzi",
        "paneer", "gobi", "aloo", "potato", "chana", "chole", "rajma", "masala", "gravy", "stew",
        "chutney", "raita", "pickle", "papad", "payasa", "payasam", "kheer", "halwa", "laddu",
        "laddoo", "mysore", "pak", "sweet", "sweets", "gulab", "jamun", "jalebi", "cake", "bread",
        "bun", "sandwich", "puff", "samosa", "bajji", "bonda", "pakoda", "pakora", "snack", "snacks",
        "noodles", "fried", "manchurian", "pasta", "soup", "salad", "fruit", "fruits", "banana",
        "apple", "mango", "ragi", "mudde", "bassaru", "holige", "obbattu", "akki", "jolada",
        "chicken", "mutton", "fish", "egg", "eggs", "prawn", "meat", "kebab", "kabab", "tikka",
        "meals", "meal", "thali", "oota", "tiffin", "lunch", "dinner", "breakfast", "banquet",
        "veg", "vegetarian", "non-veg", "nonveg", "south", "north", "indian", "cooked", "fresh",
        "biscuit", "biscuits", "cookie", "cookies", "rusk", "rusks", "atta", "flour", "wheat",
        "rava", "sooji", "poha", "avalakki", "oats", "cereal", "grain", "grains", "pulses",
        "lentil", "lentils", "toor", "moong", "urad", "masoor", "gram", "chikki", "peanut",
        "jaggery", "sugar", "salt", "oil", "milk", "tetra", "pack", "packs", "packet", "packets",
        "sealed", "packaged", "dry", "ration", "rations", "canned", "tin", "carton", "cartons",
        "bag", "bags", "kit", "kits", "sona", "masoori", "basmati", "vermicelli", "semiya",
        "mixture", "murukku", "chakli", "khakhra", "makhana", "dates", "raisins", "nuts",
        "juice", "water", "bottle", "bottles", "butter", "ghee", "jeera", "coconut", "mixed",
        "vegetable", "vegetables", "mushroom", "corn", "peas", "palak", "spinach", "bhindi",
        "brinjal", "vangi", "avial", "kootu", "khichdi", "kichadi", "bisibelebath",
    }
)

OBVIOUS_GIBBERISH_TOKENS: frozenset[str] = frozenset(
    {
        "asdf", "asdfg", "asdfgh", "qwerty", "qwert", "zxcv", "zxcvb", "hjkl", "jkl",
        "blah", "blahblah", "foobar", "foo", "bar", "baz", "xyz", "abc", "abcd", "abcde",
        "test", "testing", "tester", "demo", "sample", "none", "null", "na", "n/a",
        "hello", "hi", "hey", "gibberish", "random", "nothing", "idk", "lol", "lmao",
        "qwertyuiop", "asdfghjkl", "zxcvbnm", "aaaa", "bbbb", "xxxx", "zzzz",
    }
)

KEYBOARD_MASH_SUBSTRINGS: tuple[str, ...] = (
    "asdf", "sdfg", "dfgh", "fghj", "ghjk", "hjkl", "qwer", "wert", "erty", "rtyu",
    "tyui", "yuio", "uiop", "zxcv", "xcvb", "cvbn", "vbnm", "qazw", "wsxe", "edcr",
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


def _has_valid_gemini_key() -> str:
    key = _get_secret("GEMINI_API_KEY")
    if key and "YOUR_GEMINI" not in key and "MY_GEMINI" not in key:
        return key
    return ""


def _detect_input_language(text: str) -> str:
    """Detect whether the donor note contains Kannada script or romanized Kanglish."""
    if any("\u0c80" <= ch <= "\u0cff" for ch in text):
        return "Kannada"
    lower = text.lower()
    if any(tok in lower for tok in ("oota", "gante", "anna", "bisi bele", "chitranna", "mosaranna", "koli", "akki", "bele")):
        return "Kanglish / English"
    return "English"


def _detect_perishability(text: str) -> str:
    """Classify a food description as 'non_perishable' or 'perishable'."""
    lower = (text or "").lower()
    if any(kw in lower or kw in (text or "") for kw in NON_PERISHABLE_KEYWORDS):
        return "non_perishable"
    return "perishable"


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

    perish = str(raw.get("perishability_type") or "").strip().lower()
    if perish not in ("perishable", "non_perishable"):
        perish = _detect_perishability(food_name)

    try:
        quantity = max(1, min(600, int(float(raw.get("quantity", 40)))))
    except (TypeError, ValueError):
        quantity = 40

    max_hours = 72.0 if perish == "non_perishable" else 12.0
    default_hours = 48.0 if perish == "non_perishable" else 4.0
    try:
        safe_hours = max(0.5, min(max_hours, float(raw.get("safe_hours", default_hours))))
    except (TypeError, ValueError):
        safe_hours = default_hours

    return {
        "ok": bool(food_name),
        "food_name": food_name,
        "is_veg": is_veg,
        "quantity": quantity,
        "safe_hours": safe_hours,
        "perishability_type": perish,
        "detected_language": detected_language,
        "source": source,
        "message": message,
    }


def _local_keyword_parse(text: str) -> dict[str, Any] | None:
    """Offline fallback parser extracting dish, veg flag, perishability, quantity, and safe hours."""
    cleaned = (text or "").strip().translate(KANNADA_DIGITS)
    if not cleaned:
        return None

    lower = cleaned.lower()
    is_veg = not any(kw in lower or kw in cleaned for kw in NON_VEG_KEYWORDS)
    perish = _detect_perishability(cleaned)

    # Days or hours extraction (English, Kanglish 'gante'/'dina', Kannada 'ಗಂಟೆ'/'ದಿನ')
    days_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:days|day|dina|ದಿನ)\b", lower)
    hours_match = re.search(
        r"(?:safe(?:\s+for)?\s+)?(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours|gante|ಗಂಟೆ)\b",
        lower,
    )
    if not hours_match:
        hours_match = re.search(r"(\d+(?:\.\d+)?)\s*ಗಂಟೆ", cleaned)

    if days_match:
        safe_hours = float(days_match.group(1)) * 24.0
        if safe_hours >= 24.0:
            perish = "non_perishable"
    elif hours_match:
        safe_hours = float(hours_match.group(1))
    else:
        safe_hours = 48.0 if perish == "non_perishable" else 4.0

    max_h = 72.0 if perish == "non_perishable" else 12.0
    safe_hours = max(0.5, min(max_h, safe_hours))

    # Quantity extraction (avoid picking the safe-hours number if it appears after quantity)
    qty_match = re.search(
        r"(\d+)\s*(?:boxes|box|plates|plate|portions|portion|servings|serving|meals|meal|packs|pack|packets|packet|bags|bag|cartons|carton|kg|trays|tray|handis|handi|vessels|vessel|oota|ಊಟ|ಪ್ಲೇಟ್|ಬಾಕ್ಸ್|ಪ್ಯಾಕೆಟ್|ಕೆಜಿ)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not qty_match:
        for m in re.finditer(r"\b(\d+)\b", cleaned):
            after = cleaned[m.end() : m.end() + 12].lower()
            if not re.match(r"\s*(?:h|hr|hrs|hour|hours|day|days|gante|ಗಂಟೆ|ದಿನ)", after):
                qty_match = m
                break
    raw_num = int(qty_match.group(1)) if qty_match else 40
    if qty_match and ("tray" in lower or "ಟ್ರೇ" in cleaned):
        quantity = raw_num * 20
    elif qty_match and ("handi" in lower or "vessel" in lower):
        quantity = raw_num * 35
    elif qty_match and ("kg" in lower or "ಕೆಜಿ" in cleaned):
        quantity = raw_num * (8 if perish == "non_perishable" else 4)
    elif qty_match and ("bag" in lower or "carton" in lower):
        quantity = raw_num * 15
    else:
        quantity = raw_num
    quantity = max(1, min(600, quantity))

    # Kannada glossary matching
    matched_dishes: list[str] = []
    for kn_term, en_label, dish_veg, dish_perish in KANNADA_DISH_GLOSSARY:
        if kn_term in cleaned:
            if kn_term == "ಊಟ" and matched_dishes:
                continue
            if en_label not in matched_dishes:
                matched_dishes.append(en_label)
            if not dish_veg:
                is_veg = False
            if dish_perish == "non_perishable":
                perish = "non_perishable"
    if matched_dishes:
        food_name = " & ".join(matched_dishes[:2])
    else:
        dish_match = re.search(
            r"(?:plates|boxes|portions|servings|meals|packs|packets|bags|cartons|trays|kg|oota)\s+(?:of\s+)?([a-zA-Z0-9&\-\s]+?)(?:,|ready|left|from|safe|cooked|sealed|\bat\b|\d+\s*(?:h|hr|hrs|hour|day|gante)|$)",
            cleaned,
            flags=re.IGNORECASE,
        )
        if dish_match and dish_match.group(1).strip(" .,-"):
            food_name = dish_match.group(1).strip(" .,-")
        else:
            stripped = re.sub(
                r"^(?:we have|about|around|namdu|namma)?\s*\d+\s*(?:plates|boxes|portions|meals|packs|packets|bags|kg|oota)?\s*(?:of\s+)?",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            stripped = re.split(
                r",|safe\s+for|cooked\s+|ready\s+now|\s+at\s+|\s+from\s+|\d+\s*(?:hr|hrs|hour|hours|day|days|gante|ಗಂಟೆ|ದಿನ)",
                stripped,
                flags=re.IGNORECASE,
            )[0]
            food_name = stripped.strip(" .,-")

        if not food_name or any("\u0c80" <= ch <= "\u0cff" for ch in food_name):
            if perish == "non_perishable":
                food_name = "Sealed Dry Ration & Grain Packs"
            else:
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
        "perishability_type": perish,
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
                    "perishability_type": types.Schema(type=types.Type.STRING),
                },
                required=["food_name", "is_veg", "quantity", "safe_hours", "perishability_type"],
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
            "perishability_type": "perishable",
            "detected_language": "None",
            "source": "manual_fallback",
            "message": "Enter a food description (English or Kannada), record a voice note, or upload a photo.",
        }

    gemini_key = _has_valid_gemini_key()
    if gemini_key:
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
                message=f"Auto-filled via Google Gemini ({detected_lang} intake). Review details and confirm safety below.",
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
                "perishability_type": "perishable",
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
                "perishability_type": "perishable",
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
        "perishability_type": "perishable",
        "detected_language": detected_lang,
        "source": "manual_fallback",
        "message": "Photo-only upload requires GEMINI_API_KEY in secrets. Complete the manual form below.",
    }


# =============================================================================
# 1. STRICT GIBBERISH FOOD-NAME VALIDATOR & CLICKABLE AI SUGGESTIONS
# =============================================================================
def _token_similarity(a: str, b: str) -> float:
    """Compute lightweight character trigram Jaccard similarity for typo-aware dish suggestions."""
    sa = re.sub(r"[^a-z]", "", a.lower())
    sb = re.sub(r"[^a-z]", "", b.lower())
    if not sa or not sb:
        return 0.0
    if sa in sb or sb in sa:
        return 0.75
    ga = {sa[i : i + 3] for i in range(max(1, len(sa) - 2))}
    gb = {sb[i : i + 3] for i in range(max(1, len(sb) - 2))}
    return len(ga & gb) / float(len(ga | gb))


def _pick_local_suggestions(raw_text: str, perishability_type: str = "perishable") -> list[str]:
    pool = KNOWN_NON_PERISHABLE_ITEMS if perishability_type == "non_perishable" else KNOWN_PERISHABLE_DISHES
    scored = sorted(pool, key=lambda item: _token_similarity(raw_text, item), reverse=True)
    # If similarity is near zero, return 3 high-frequency Mysuru defaults
    if not scored or _token_similarity(raw_text, scored[0]) < 0.08:
        return list(pool[:3])
    return list(scored[:3])


def _heuristic_check_food_name(food_name: str, perishability_type: str = "perishable") -> tuple[bool, str]:
    """Deterministic strict gibberish / non-food detector for English, Kannada, and Kanglish names."""
    cleaned = (food_name or "").strip()
    if len(cleaned) < 3:
        return False, "Food item name is too short. Select a valid dish or packaged item below."

    # Allow valid Kannada script names if they contain Kannada letters and at least 3 chars
    has_kannada = any("\u0c80" <= ch <= "\u0cff" for ch in cleaned)
    if has_kannada:
        kn_chars = [ch for ch in cleaned if "\u0c80" <= ch <= "\u0cff"]
        if len(kn_chars) >= 3:
            return True, "Valid Kannada food item name."
        return False, "Food name contains incomplete Kannada text. Pick a valid item below."

    letters_only = re.sub(r"[^a-zA-Z]", "", cleaned)
    if len(letters_only) < 3:
        return False, "Food item name cannot be mostly numbers or symbols. Select a valid item below."

    # Reject excessive repeated characters (e.g. "aaaaa", "zzzzz", "biryaniiiiii")
    if re.search(r"(.)\1{3,}", cleaned.lower()):
        return False, "Detected repeated random characters instead of a valid food name."

    lower = cleaned.lower()
    tokens = re.findall(r"[a-z]+", lower)
    if not tokens:
        return False, "Enter a recognizable dish or packaged food item."

    # Reject keyboard mashing or obvious placeholder/test strings
    for tok in tokens:
        if tok in OBVIOUS_GIBBERISH_TOKENS:
            return False, f"'{cleaned}' looks like placeholder or gibberish text rather than a real food item."
        if any(mash in tok for mash in KEYBOARD_MASH_SUBSTRINGS):
            return False, f"'{cleaned}' appears to be random keyboard input rather than a valid food item."

    # Check if at least one token matches our Mysuru/Indian food & ration lexicon
    lexicon_hits = sum(1 for tok in tokens if tok in FOOD_WORD_LEXICON)
    if lexicon_hits >= 1:
        # Still guard against mixed gibberish like "rice xkcdjklq"
        for tok in tokens:
            if len(tok) >= 5 and tok not in FOOD_WORD_LEXICON:
                vowels = sum(1 for c in tok if c in "aeiouy")
                if vowels == 0 or (len(tok) >= 7 and vowels / len(tok) < 0.16):
                    return False, f"'{cleaned}' contains unrecognized gibberish word '{tok}'. Pick a clean dish name below."
        return True, "Valid food item name."

    # No direct lexicon match: inspect pronounceability / vowel ratio & consonant runs strictly
    for tok in tokens:
        if len(tok) >= 4:
            vowels = sum(1 for c in tok if c in "aeiouy")
            if vowels == 0:
                return False, f"'{cleaned}' has no vowels and does not appear to be a valid food item."
            if re.search(r"[bcdfghjklmnpqrstvwxz]{5,}", tok):
                return False, f"'{cleaned}' contains an unpronounceable consonant sequence."

    # Strict check: without Gemini online, require at least one known food term or close typo similarity
    best_sim = max(
        (_token_similarity(cleaned, dish) for dish in (KNOWN_PERISHABLE_DISHES + KNOWN_NON_PERISHABLE_ITEMS)),
        default=0.0,
    )
    if best_sim >= 0.45:
        return False, f"'{cleaned}' looks like a misspelled or unclear dish name. Choose one of the suggested valid names below."
    return False, f"'{cleaned}' is not recognized as a valid food item. Please select one of the suggested names below or enter a clear dish name."


def _call_gemini_validate_food(
    api_key: str,
    food_name: str,
    perishability_type: str,
) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        f"Validate whether this surplus food donation item name is a genuine, clear food dish or packaged food item "
        f"(category: {perishability_type}) for Mysuru, India.\n"
        f"Input food name: '{food_name}'\n"
        "Reject gibberish, keyboard mash, test placeholders, random characters, non-food objects, or badly garbled typos. "
        "Always return 3 clean, realistic Mysuru food dish or packaged item suggestions (close corrections if it was a typo, or popular valid Mysuru items if gibberish)."
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "is_valid": types.Schema(type=types.Type.BOOLEAN),
                    "reason": types.Schema(type=types.Type.STRING),
                    "suggestions": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.STRING),
                    ),
                },
                required=["is_valid", "reason", "suggestions"],
            ),
        ),
    )
    parsed = json.loads((response.text or "{}").strip())
    if not isinstance(parsed, dict):
        raise ValueError("Invalid Gemini validation payload.")
    return parsed


def validate_food_name_and_suggest(
    food_name: str,
    perishability_type: str = "perishable",
) -> dict[str, Any]:
    """Strictly validate a food item name, blocking gibberish and returning 3 clickable valid suggestions."""
    cleaned = (food_name or "").strip()
    local_ok, local_reason = _heuristic_check_food_name(cleaned, perishability_type=perishability_type)
    local_suggestions = _pick_local_suggestions(cleaned, perishability_type=perishability_type)

    # Fast-path: obvious empty/tiny/keyboard mash is always rejected immediately
    if len(cleaned) < 3 or re.search(r"(.)\1{3,}", cleaned.lower()):
        return {
            "is_valid": False,
            "reason": local_reason,
            "suggestions": local_suggestions[:3],
            "source": "strict_local_guard",
        }

    gemini_key = _has_valid_gemini_key()
    if gemini_key:
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(_call_gemini_validate_food, gemini_key, cleaned, perishability_type)
                res = future.result(timeout=TIMEOUT_SECONDS)
            sugg = [str(s).strip() for s in (res.get("suggestions") or []) if str(s).strip()][:3]
            if len(sugg) < 3:
                for fallback_item in local_suggestions:
                    if fallback_item not in sugg:
                        sugg.append(fallback_item)
                    if len(sugg) == 3:
                        break
            return {
                "is_valid": bool(res.get("is_valid", False)),
                "reason": str(res.get("reason") or ("Valid food item." if res.get("is_valid") else local_reason)),
                "suggestions": sugg[:3],
                "source": "gemini_direct",
            }
        except Exception:
            pass

    return {
        "is_valid": local_ok,
        "reason": local_reason,
        "suggestions": local_suggestions[:3],
        "source": "local_validator",
    }


# =============================================================================
# 2. AI-SUGGESTED EXPIRY / SAFE-TO-EAT WINDOW ADVISOR (REQUIRES USER APPROVAL)
# =============================================================================
def _local_expiry_advice(
    food_name: str,
    perishability_type: str = "perishable",
    storage_mode: str = "Hot Held (>60°C)",
    is_veg: bool = True,
) -> dict[str, Any]:
    """Deterministic FSSAI-aligned expiry suggestion fallback."""
    lower = (food_name or "").lower()
    if perishability_type == "non_perishable":
        if any(k in lower for k in ("rice", "dal", "atta", "flour", "oil", "canned", "grain", "lentil")):
            return {
                "suggested_hours": 72.0,
                "min_hours": 24.0,
                "max_hours": 72.0,
                "urgency_tier": "flexible",
                "rationale": "Sealed dry staples and grains remain shelf-stable at ambient temperature; a 72-hour pickup window keeps urgent cooked meals prioritized.",
                "source": "fssai_rule_advisor",
            }
        return {
            "suggested_hours": 48.0,
            "min_hours": 12.0,
            "max_hours": 72.0,
            "urgency_tier": "flexible",
            "rationale": "Unopened packaged dry foods and snacks safely support a relaxed 48-hour collection window with lower dispatch urgency.",
            "source": "fssai_rule_advisor",
        }

    # Perishable cooked / fresh food
    if storage_mode == "Chilled (<5°C)":
        suggested = 5.0 if not is_veg else 6.0
        rationale = "Chilled storage (<5°C) slows microbial growth; 5–6 hours total safe window is recommended for Mysuru cold-box dispatch."
    elif any(k in lower for k in ("curd", "raita", "milk", "payasa", "chutney", "coconut", "fish", "prawn", "egg")):
        suggested = 2.5 if not is_veg else 3.0
        rationale = "Dairy, coconut chutney, or seafood/egg items spoil faster in Mysuru climate—keep the safe pickup window tight (2.5–3 hours)."
    elif not is_veg or any(k in lower for k in ("chicken", "mutton", "meat", "biryani")):
        suggested = 3.5
        rationale = "Cooked non-veg dishes require stricter hot-holding (>60°C) and a tighter 3.5-hour window to guarantee safe consumption."
    elif storage_mode == "Freshly Cooked (<2 hrs)":
        suggested = 3.5
        rationale = "Unheated freshly cooked food should be distributed and consumed within 3.5–4 hours under FSSAI guidelines."
    else:
        suggested = 4.0
        rationale = "Hot-held vegetarian cooked meals (>60°C) safely support a standard 4-hour redistribution window."

    return {
        "suggested_hours": suggested,
        "min_hours": 1.0,
        "max_hours": 8.0,
        "urgency_tier": "urgent" if suggested <= 1.0 else "standard",
        "rationale": rationale,
        "source": "fssai_rule_advisor",
    }


def _call_gemini_expiry_advice(
    api_key: str,
    food_name: str,
    perishability_type: str,
    storage_mode: str,
    is_veg: bool,
) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        f"Recommend a conservative safe-to-eat / pickup window in hours for a Mysuru food rescue donation.\n"
        f"Dish/Item: {food_name}\n"
        f"Category: {perishability_type}\n"
        f"Diet: {'Vegetarian' if is_veg else 'Non-Vegetarian'}\n"
        f"Storage Mode: {storage_mode}\n"
        "For perishable cooked food return 1.5 to 6.0 hours. For non-perishable sealed dry goods return 24.0 to 72.0 hours. "
        "Provide a 1-sentence FSSAI-aware rationale. Human donor will review and approve."
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "suggested_hours": types.Schema(type=types.Type.NUMBER),
                    "rationale": types.Schema(type=types.Type.STRING),
                },
                required=["suggested_hours", "rationale"],
            ),
        ),
    )
    return json.loads((response.text or "{}").strip())


def suggest_expiry_window(
    food_name: str,
    perishability_type: str = "perishable",
    storage_mode: str = "Hot Held (>60°C)",
    is_veg: bool = True,
) -> dict[str, Any]:
    """Recommend a safe expiry window (hours) with rationale for explicit human approval."""
    fallback = _local_expiry_advice(food_name, perishability_type, storage_mode, is_veg)
    gemini_key = _has_valid_gemini_key()
    if gemini_key and (food_name or "").strip():
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    _call_gemini_expiry_advice,
                    gemini_key,
                    food_name.strip(),
                    perishability_type,
                    storage_mode,
                    is_veg,
                )
                res = future.result(timeout=TIMEOUT_SECONDS)
            raw_h = float(res.get("suggested_hours", fallback["suggested_hours"]))
            clamped = round(max(fallback["min_hours"], min(fallback["max_hours"], raw_h)) * 2.0) / 2.0
            return {
                **fallback,
                "suggested_hours": clamped,
                "rationale": str(res.get("rationale") or fallback["rationale"]),
                "source": "gemini_direct",
            }
        except Exception:
            pass
    return fallback


# =============================================================================
# 3. KANNADA + ENGLISH VOICE-TO-TEXT INTAKE (gemini-3.5-transcribe)
# =============================================================================
def _call_gemini_transcribe(api_key: str, audio_bytes: bytes, audio_mime: str) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=GEMINI_TRANSCRIBE_MODEL,
        contents=[
            types.Part.from_text(
                text=(
                    "Transcribe this spoken Mysuru surplus food donation note accurately. "
                    "The speaker may use Kannada, English, or mixed Kanglish. "
                    "Return only the clean transcript text without extra commentary."
                )
            ),
            types.Part.from_bytes(data=audio_bytes, mime_type=audio_mime),
        ],
    )
    return (response.text or "").strip()


def transcribe_voice_intake(
    audio_bytes: bytes | None,
    audio_mime: str = "audio/wav",
    fallback_text: str = "",
) -> dict[str, Any]:
    """Transcribe Kannada/English/Kanglish audio via gemini-3.5-transcribe and parse structured surplus fields."""
    if not audio_bytes and not fallback_text.strip():
        return {
            "ok": False,
            "transcript": "",
            "parsed": None,
            "source": "no_audio",
            "message": "Record a short Kannada or English voice note first, then click Transcribe & Auto-Fill.",
        }

    transcript = fallback_text.strip()
    transcribe_source = "fallback_text"

    if audio_bytes:
        gemini_key = _has_valid_gemini_key()
        if gemini_key:
            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(_call_gemini_transcribe, gemini_key, audio_bytes, audio_mime)
                    transcript = future.result(timeout=TIMEOUT_SECONDS)
                transcribe_source = "gemini_transcribe"
            except Exception as exc:
                if not transcript:
                    return {
                        "ok": False,
                        "transcript": "",
                        "parsed": None,
                        "source": "transcribe_error",
                        "message": f"Voice transcription could not reach Gemini ({exc}). Type your Kannada/English note or use a sample below.",
                    }
        elif not transcript:
            return {
                "ok": False,
                "transcript": "",
                "parsed": None,
                "source": "missing_api_key",
                "message": "Audio captured! Configure GEMINI_API_KEY in secrets to enable live Kannada + English speech-to-text, or type/load a Kannada note below.",
            }

    parsed = parse_surplus_intake(text=transcript)
    return {
        "ok": bool(parsed.get("ok")),
        "transcript": transcript,
        "parsed": parsed,
        "source": transcribe_source,
        "message": (
            f"Transcribed ({parsed.get('detected_language', 'English/Kannada')}): \"{transcript}\" — form auto-filled."
            if parsed.get("ok")
            else f"Transcribed text: \"{transcript}\" — review and complete the fields below."
        ),
    }


# =============================================================================
# 4. MULTIMODAL PHOTO & CONTAINER PORTION ESTIMATION
# =============================================================================
def _local_portion_estimate(
    text: str = "",
    container_hint: str = "",
    perishability_type: str = "perishable",
) -> dict[str, Any]:
    """Estimate portion count and min-max range from vessel/tray/weight hints offline."""
    combined = f"{text or ''} {container_hint or ''}".strip().translate(KANNADA_DIGITS)
    lower = combined.lower()

    m_tray = re.search(r"(\d+)\s*(?:(?:large|full|big|steel|catering|deep|buffet|medium|half)\s+)*(?:trays|tray|ಟ್ರೇ)", lower)
    m_handi = re.search(r"(\d+)\s*(?:(?:large|big|steel|heavy|catering|medium)\s+)*(?:handis|handi|degchis|degchi|vessels|vessel|pots|pot|drums|drum)", lower)
    m_kg = re.search(r"(\d+(?:\.\d+)?)\s*(?:kg|kgs|kilo|kilos|ಕೆಜಿ)", lower)
    m_bag = re.search(r"(\d+)\s*(?:(?:large|big|sealed|dry|bulk|medium|small)\s+)*(?:bags|bag|sacks|sack|cartons|carton|boxes|box|packs|pack|packets|packet)", lower)
    m_num = re.search(r"\b(\d+)\b", lower)

    if m_tray:
        cnt = int(m_tray.group(1))
        est = max(10, min(600, cnt * 22))
        lo, hi = max(5, cnt * 18), min(600, cnt * 26)
        vessel = f"{cnt} catering tray(s) (~18–26 meals per full tray)"
        conf = "Medium"
    elif m_handi:
        cnt = int(m_handi.group(1))
        est = max(15, min(600, cnt * 38))
        lo, hi = max(10, cnt * 32), min(600, cnt * 45)
        vessel = f"{cnt} large cooking vessel(s) (~32–45 meals each)"
        conf = "Medium"
    elif m_kg:
        kg = float(m_kg.group(1))
        per_kg = 8.0 if perishability_type == "non_perishable" else 4.0
        est = max(5, min(600, int(round(kg * per_kg))))
        lo, hi = max(5, int(round(est * 0.85))), min(600, int(round(est * 1.15)))
        vessel = f"{kg:g} kg ({'dry staples ~8 portions/kg' if perishability_type == 'non_perishable' else 'cooked food ~4 meals/kg'})"
        conf = "High"
    elif m_bag:
        cnt = int(m_bag.group(1))
        mult = 12 if perishability_type == "non_perishable" and any(w in lower for w in ("bag", "sack", "carton")) else 1
        est = max(5, min(600, cnt * mult))
        lo, hi = max(5, int(round(est * 0.9))), min(600, int(round(est * 1.1)))
        vessel = f"{cnt} packed unit(s) ({'bulk bags/cartons' if mult > 1 else 'individual meal boxes/packs'})"
        conf = "High" if mult == 1 else "Medium"
    elif m_num:
        est = max(5, min(600, int(m_num.group(1))))
        lo, hi = max(5, int(round(est * 0.9))), min(600, int(round(est * 1.1)))
        vessel = "Estimated from numeric count in note"
        conf = "Estimated"
    else:
        est, lo, hi = 40, 35, 45
        vessel = "Standard Mysuru surplus batch (add container count or food photo for tighter precision)"
        conf = "Estimated"

    return {
        "ok": True,
        "estimated_portions": est,
        "min_portions": lo,
        "max_portions": hi,
        "confidence": conf,
        "vessel_summary": vessel,
        "reasoning": f"Estimated {lo}–{hi} portions based on {vessel}. Adjust before confirming.",
        "source": "container_heuristic",
    }


def _call_gemini_portion_estimate(
    api_key: str,
    text: str,
    container_hint: str,
    image_bytes: bytes | None,
    image_mime: str,
    perishability_type: str,
) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    parts: list[Any] = [
        types.Part.from_text(
            text=(
                "Estimate the number of realistic adult Indian meal portions (1 cooked meal ~ 400g) "
                "from the food photo and/or container description.\n"
                f"Category: {perishability_type}\n"
                f"Description: {text or 'Not provided'}\n"
                f"Container/Vessel Hint: {container_hint or 'Not provided'}\n"
                "Return realistic estimated_portions, min_portions, max_portions (1 to 600), "
                "confidence ('High', 'Medium', or 'Estimated'), vessel_summary, and concise reasoning."
            )
        )
    ]
    if image_bytes:
        parts.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=parts,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "estimated_portions": types.Schema(type=types.Type.INTEGER),
                    "min_portions": types.Schema(type=types.Type.INTEGER),
                    "max_portions": types.Schema(type=types.Type.INTEGER),
                    "confidence": types.Schema(type=types.Type.STRING),
                    "vessel_summary": types.Schema(type=types.Type.STRING),
                    "reasoning": types.Schema(type=types.Type.STRING),
                },
                required=[
                    "estimated_portions",
                    "min_portions",
                    "max_portions",
                    "confidence",
                    "vessel_summary",
                    "reasoning",
                ],
            ),
        ),
    )
    return json.loads((response.text or "{}").strip())


def estimate_portions_from_input(
    text: str = "",
    container_hint: str = "",
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    perishability_type: str = "perishable",
) -> dict[str, Any]:
    """Estimate meal portion count & confidence range from a dish/vessel photo and/or container description."""
    fallback = _local_portion_estimate(
        text=text,
        container_hint=container_hint,
        perishability_type=perishability_type,
    )
    gemini_key = _has_valid_gemini_key()
    if gemini_key and (image_bytes or text.strip() or container_hint.strip()):
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    _call_gemini_portion_estimate,
                    gemini_key,
                    text.strip(),
                    container_hint.strip(),
                    image_bytes,
                    image_mime,
                    perishability_type,
                )
                res = future.result(timeout=TIMEOUT_SECONDS)
            est = max(5, min(600, int(res.get("estimated_portions", fallback["estimated_portions"]))))
            lo = max(5, min(est, int(res.get("min_portions", max(5, int(est * 0.85))))))
            hi = max(est, min(600, int(res.get("max_portions", min(600, int(est * 1.15))))))
            conf = str(res.get("confidence", "Medium"))
            if conf not in ("High", "Medium", "Estimated"):
                conf = "Medium"
            return {
                "ok": True,
                "estimated_portions": est,
                "min_portions": lo,
                "max_portions": hi,
                "confidence": conf,
                "vessel_summary": str(res.get("vessel_summary") or fallback["vessel_summary"]),
                "reasoning": str(res.get("reasoning") or fallback["reasoning"]),
                "source": "gemini_vision" if image_bytes else "gemini_direct",
            }
        except Exception:
            pass
    return fallback

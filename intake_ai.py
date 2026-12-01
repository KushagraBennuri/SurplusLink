"""Direct Google Gemini food intake parser, Kannada/English voice-to-text transcription,
strict gibberish food-name blocker with AI suggestions, dish-aware expiry advisor,
and multimodal photo/container portion estimation (with 8s timeout and offline fallbacks).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import json
import os
import re
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

TIMEOUT_SECONDS = 25
GEMINI_MODEL = "gemini-4-hydrogen"

GEMINI_MODEL_CHAIN: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
)

GROQ_API_BASE = "https://api.groq.com/openai/v1"
GROQ_TEXT_MODEL = "llama-3.3-70b-versatile"
GROQ_AUDIO_MODEL = "whisper-large-v3-turbo"
GROQ_TIMEOUT_SECONDS = 8

COOLDOWN_QUOTA_SECONDS = 600
COOLDOWN_AUTH_SECONDS = 900
COOLDOWN_TRANSIENT_SECONDS = 180

_DISALLOWED_MODEL_SUBSTRINGS: tuple[str, ...] = (
    "gemini-1.5",
    "gemini-2.0",
    "gemini-1.0",
    "embedding",
    "imagen",
    "veo",
    "lyria",
    "genie",
    "tts",
    "-image",
    "-live",
    "aqa",
    "bisection",
    "robotics",
    "computer-use",
    "deep-research",
    "decision",
)

_WORKING_MODEL_CACHE: dict[str, str] = {}
_DISCOVERED_MODELS_CACHE: list[str] | None = None
_QUOTA_EXHAUSTED_MODELS: set[str] = set()
_GEMINI_COOLDOWN_UNTIL: float = 0.0
_GEMINI_COOLDOWN_REASON: str = ""
_GEMINI_COOLDOWN_DETAIL: str = ""
_LAST_GEMINI_ERROR_DETAIL: str = ""

KANNADA_SAMPLE_NOTE = (
    "ನಮ್ಮ ಹೋಟೆಲ್‌ನಲ್ಲಿ 60 ಊಟ ಬಿಸಿ ಬಿಸಿ ಬಿಸಿಬೇಳೆ ಬಾತ್ ಮತ್ತು ಅನ್ನ ಸಾಂಬಾರ್ ಇದೆ, 3 ಗಂಟೆ ಸುರಕ್ಷಿತ"
)

HINDI_SAMPLE_NOTE = (
    "हमारे किचन में 50 प्लेट गरम वेज पुलाव और दाल तड़का तैयार है, 4 घंटे तक सुरक्षित है"
)

SYSTEM_PROMPT = (
    "You extract surplus food donation details for Mysuru hotels, canteens, caterers, and grocery donors. "
    "Inputs may be in English, Kannada script (ಕನ್ನಡ), Kanglish (romanized Kannada), Hindi script (हिन्दी), or Hinglish (romanized Hindi), plus optional food photos. "
    "Always translate and normalize food_name into clear, natural English (e.g., 'Bisi Bele Bath & Rice Sambar', 'Veg Pulao & Dal Tadka', or 'Sealed Sona Masoori Rice Bags'). "
    "Return ONLY valid JSON matching these exact keys: "
    '{"food_name": string, "is_veg": boolean, "quantity": integer, "safe_hours": number, "perishability_type": "perishable" | "non_perishable"}. '
    "Use 'non_perishable' for sealed packaged dry goods, raw rice/grains, dal, biscuits, canned goods, tetra-pack milk/juice, or dry rations. "
    "Use 'perishable' for freshly cooked meals, curries, rice dishes, sweets, dairy, or cut produce. "
    "Estimate realistic meal portions if given boxes/trays/kg/oota/thali (e.g., 1 box/oota/thali = 1 meal, 1 catering tray ~ 20 meals, 1 kg cooked ~ 4 meals, 1 kg raw rice/dal ~ 8 portions) "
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
    "चिकन",
    "मटन",
    "मछली",
    "अंडा",
    "अंडे",
    "मांस",
    "नॉन वेज",
    "नॉन-वेज",
    "anda",
    "andaa",
    "machli",
    "murga",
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
    "सूखा राशन",
    "राशन",
    "बिस्कुट",
    "बिस्किट",
    "आटा",
    "कच्चा चावल",
    "सूखी दाल",
    "पैकेट",
    "बंद पैकेट",
    "अनाज",
    "sukha rashan",
    "rashan",
)

KANNADA_DIGITS = str.maketrans("೦೧೨೩೪೫೬೭೮೯", "0123456789")
HINDI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
INDIC_DIGITS = str.maketrans("೦೧೨೩೪೫೬೭೮೯०१२३४५६७८९", "01234567890123456789")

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

HINDI_DISH_GLOSSARY: tuple[tuple[str, str, bool, str], ...] = (
    ("चिकन बिरयानी", "Chicken Biryani", False, "perishable"),
    ("मटन बिरयानी", "Mutton Biryani", False, "perishable"),
    ("अंडा करी", "Egg Curry & Rice", False, "perishable"),
    ("अंडा", "Egg Curry & Rice", False, "perishable"),
    ("चिकन", "Chicken Curry & Rice", False, "perishable"),
    ("वेज पुलाव", "Vegetable Pulao", True, "perishable"),
    ("पुलाव", "Vegetable Pulao", True, "perishable"),
    ("बिरयानी", "Vegetable Biryani", True, "perishable"),
    ("दाल तड़का", "Dal Tadka", True, "perishable"),
    ("दाल चावल", "Dal & Steamed Rice", True, "perishable"),
    ("राजमा चावल", "Rajma Chawal", True, "perishable"),
    ("छोले चावल", "Chole Chawal", True, "perishable"),
    ("खिचड़ी", "Vegetable Khichdi", True, "perishable"),
    ("पनीर", "Paneer Curry & Roti", True, "perishable"),
    ("रोटी सब्ज़ी", "Roti & Sabzi", True, "perishable"),
    ("रोटी सब्जी", "Roti & Sabzi", True, "perishable"),
    ("रोटी", "Chapati / Roti", True, "perishable"),
    ("सब्ज़ी", "Mixed Veg Sabzi", True, "perishable"),
    ("सब्जी", "Mixed Veg Sabzi", True, "perishable"),
    ("पूरी", "Poori & Aloo Sabzi", True, "perishable"),
    ("दही चावल", "Curd Rice", True, "perishable"),
    ("खीर", "Sweet Kheer", True, "perishable"),
    ("हलवा", "Sweet Halwa", True, "perishable"),
    ("सूखा राशन", "Sealed Dry Ration Kits", True, "non_perishable"),
    ("राशन", "Sealed Dry Ration Kits", True, "non_perishable"),
    ("बिस्कुट", "Sealed Biscuit & Rusk Packs", True, "non_perishable"),
    ("बिस्किट", "Sealed Biscuit & Rusk Packs", True, "non_perishable"),
    ("आटा", "Sealed Whole Wheat Atta Packs", True, "non_perishable"),
    ("कच्चा चावल", "Sealed Raw Rice Bags", True, "non_perishable"),
    ("दाल", "Dal Tadka", True, "perishable"),
    ("चावल", "Steamed Rice", True, "perishable"),
    ("थाली", "Indian Veg Thali Meals", True, "perishable"),
    ("खाना", "Cooked Indian Veg Meals", True, "perishable"),
)

INDIC_DISH_GLOSSARY = KANNADA_DISH_GLOSSARY + HINDI_DISH_GLOSSARY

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
        "chawal", "sabji", "khana", "dahi", "rashan", "pulaav", "tandoori", "kulcha",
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
    """Read secret from Streamlit secrets (flat or nested sections) first, then environment variables."""
    try:
        import streamlit as st

        secrets_obj = st.secrets
        if key in secrets_obj:
            val = str(secrets_obj[key] or "").strip().strip('"').strip("'")
            if val:
                return val
        for section_key in list(secrets_obj.keys()):
            section = secrets_obj[section_key]
            if hasattr(section, "get") and key in section:
                val = str(section[key] or "").strip().strip('"').strip("'")
                if val:
                    return val
    except Exception:
        pass
    return os.getenv(key, "").strip().strip('"').strip("'")


def _has_valid_gemini_key() -> str:
    for env_key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        key = _get_secret(env_key)
        if key and not any(tok in key.upper() for tok in ("YOUR_GEMINI", "MY_GEMINI", "YOUR_API_KEY")):
            return key
    return ""


def _has_valid_groq_key() -> str:
    key = _get_secret("GROQ_API_KEY")
    if key and not any(tok in key.upper() for tok in ("YOUR_GROQ", "MY_GROQ")):
        return key
    return ""


def get_groq_text_model() -> str:
    """Return configured Groq JSON/text backup model name."""
    return _get_secret("GROQ_TEXT_MODEL") or GROQ_TEXT_MODEL


def get_groq_audio_model() -> str:
    """Return configured Groq Whisper audio transcription backup model name."""
    return _get_secret("GROQ_AUDIO_MODEL") or GROQ_AUDIO_MODEL


def clear_gemini_cooldown() -> None:
    """Reset Gemini cooldown circuit breaker and exhausted-model tracking so Tier 1 retries immediately."""
    global _GEMINI_COOLDOWN_UNTIL, _GEMINI_COOLDOWN_REASON, _GEMINI_COOLDOWN_DETAIL, _LAST_GEMINI_ERROR_DETAIL
    _GEMINI_COOLDOWN_UNTIL = 0.0
    _GEMINI_COOLDOWN_REASON = ""
    _GEMINI_COOLDOWN_DETAIL = ""
    _LAST_GEMINI_ERROR_DETAIL = ""
    _QUOTA_EXHAUSTED_MODELS.clear()


def is_gemini_in_cooldown() -> bool:
    """Return True while the Gemini circuit breaker is actively paused after a failure."""
    global _GEMINI_COOLDOWN_UNTIL, _GEMINI_COOLDOWN_REASON, _GEMINI_COOLDOWN_DETAIL
    if _GEMINI_COOLDOWN_UNTIL <= 0.0:
        return False
    if time.monotonic() >= _GEMINI_COOLDOWN_UNTIL:
        _GEMINI_COOLDOWN_UNTIL = 0.0
        _GEMINI_COOLDOWN_REASON = ""
        _GEMINI_COOLDOWN_DETAIL = ""
        return False
    return True


def get_gemini_cooldown_status() -> dict[str, Any]:
    """Return human-readable circuit-breaker status for the donor intake UI."""
    active = is_gemini_in_cooldown()
    remaining = max(0, int(round(_GEMINI_COOLDOWN_UNTIL - time.monotonic()))) if active else 0
    return {
        "in_cooldown": active,
        "remaining_seconds": remaining,
        "reason": _GEMINI_COOLDOWN_REASON if active else "",
        "detail": _GEMINI_COOLDOWN_DETAIL if active else "",
        "last_error": _LAST_GEMINI_ERROR_DETAIL,
        "gemini_configured": bool(_has_valid_gemini_key()),
        "groq_configured": bool(_has_valid_groq_key()),
    }


def _is_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "api_key_invalid",
            "api key not valid",
            "permission_denied",
            "403",
            "401",
            "unauthorized",
            "invalid api key",
        )
    )


def _sanitize_error_hint(exc: Exception) -> str:
    """Return a concise, secret-free diagnostic summary for user-facing fallback messages."""
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return "google-genai SDK is not installed in this Python environment"
    if isinstance(exc, FuturesTimeoutError) or "timed out" in str(exc).lower():
        return f"request timed out after {TIMEOUT_SECONDS}s"
    raw = re.sub(r"\s+", " ", str(exc) or exc.__class__.__name__).strip()
    raw = re.sub(r"AIza[0-9A-Za-z_\-]{10,}", "[redacted-key]", raw)
    if "{'error':" in raw or '{"error":' in raw:
        code_m = re.search(r"\b(400|401|403|404|429|500|502|503|504)\b", raw)
        status_m = re.search(r"\b(INVALID_ARGUMENT|PERMISSION_DENIED|NOT_FOUND|RESOURCE_EXHAUSTED|UNAVAILABLE|INTERNAL)\b", raw)
        parts = [p for p in (code_m.group(1) if code_m else "", status_m.group(1) if status_m else "") if p]
        if parts:
            return " ".join(parts)
    if len(raw) > 120:
        raw = raw[:117].rstrip() + "..."
    return raw or exc.__class__.__name__


def _trip_gemini_cooldown(exc: Exception) -> str:
    """Classify Gemini failures; enter multi-minute cooldown only on confirmed quota (429) or auth (401/403) errors."""
    global _GEMINI_COOLDOWN_UNTIL, _GEMINI_COOLDOWN_REASON, _GEMINI_COOLDOWN_DETAIL, _LAST_GEMINI_ERROR_DETAIL
    hint = _sanitize_error_hint(exc)
    _LAST_GEMINI_ERROR_DETAIL = hint

    if isinstance(exc, FuturesTimeoutError) or "timed out" in str(exc).lower():
        return "timeout"
    if _is_quota_exhausted_error(exc):
        reason = "quota_exhausted"
        duration = COOLDOWN_QUOTA_SECONDS
        detail = (
            "Gemini Free Tier daily quota reached across active models (429) — paused for "
            f"{duration // 60} min. Backup/local engines are active; upgrade or select a billing-enabled key in Settings > Secrets for higher limits."
        )
        _GEMINI_COOLDOWN_UNTIL = time.monotonic() + duration
        _GEMINI_COOLDOWN_REASON = reason
        _GEMINI_COOLDOWN_DETAIL = detail
        return reason
    if _is_auth_error(exc):
        reason = "auth_error"
        duration = COOLDOWN_AUTH_SECONDS
        detail = (
            f"Gemini API key check failed ({hint}) — paused for "
            f"{duration // 60} min. Check GEMINI_API_KEY in Settings > Secrets; backup/local engines remain active."
        )
        _GEMINI_COOLDOWN_UNTIL = time.monotonic() + duration
        _GEMINI_COOLDOWN_REASON = reason
        _GEMINI_COOLDOWN_DETAIL = detail
        return reason
    return "unavailable"


def reset_model_cache() -> None:
    """Clear cached active, discovered, quota-exhausted models and circuit-breaker cooldown."""
    global _DISCOVERED_MODELS_CACHE
    _WORKING_MODEL_CACHE.clear()
    _DISCOVERED_MODELS_CACHE = None
    clear_gemini_cooldown()


def get_active_gemini_model() -> str:
    """Return the currently resolved/configured shared Gemini model name."""
    if _WORKING_MODEL_CACHE.get("multimodal"):
        return _WORKING_MODEL_CACHE["multimodal"]
    override = _get_secret("GEMINI_MODEL")
    return override or GEMINI_MODEL


def _candidate_models() -> list[str]:
    """Build ordered, deduplicated list of active non-deprecated Gemini multimodal models, skipping exhausted ones."""
    candidates: list[str] = []
    cached = _WORKING_MODEL_CACHE.get("multimodal")
    if cached and cached not in _QUOTA_EXHAUSTED_MODELS:
        candidates.append(cached)

    override = _get_secret("GEMINI_MODEL")
    if override and override not in candidates and override not in _QUOTA_EXHAUSTED_MODELS:
        candidates.append(override)

    if _DISCOVERED_MODELS_CACHE:
        for discovered in _DISCOVERED_MODELS_CACHE:
            if discovered not in candidates and discovered not in _QUOTA_EXHAUSTED_MODELS:
                candidates.append(discovered)

    for model_name in GEMINI_MODEL_CHAIN:
        if model_name not in candidates and model_name not in _QUOTA_EXHAUSTED_MODELS:
            candidates.append(model_name)

    # If every known model was previously marked exhausted, retry the chain once in case quota rolled over
    if not candidates:
        candidates = list(GEMINI_MODEL_CHAIN)
    return candidates


def _is_model_unavailable_error(exc: Exception) -> bool:
    """Return True when Gemini responds with 404 NOT_FOUND or unsupported method for a model alias."""
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "404",
            "not_found",
            "not found",
            "is not supported for generatecontent",
            "is not supported for",
            "model is not available",
            "unknown model",
        )
    )


def _is_quota_exhausted_error(exc: Exception) -> bool:
    """Return True when Gemini responds with 429 RESOURCE_EXHAUSTED / rate-limit quota errors."""
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "429",
            "resource_exhausted",
            "quota exceeded",
            "rate limit",
            "rate-limit",
            "too many requests",
        )
    )


def _make_gemini_client(api_key: str) -> Any:
    """Create a google-genai Client configured with standard telemetry header."""
    from google import genai
    from google.genai import types

    try:
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                headers={"User-Agent": "aistudio-build"},
            ),
        )
    except Exception:
        try:
            return genai.Client(
                api_key=api_key,
                http_options={"headers": {"User-Agent": "aistudio-build"}},
            )
        except Exception:
            return genai.Client(api_key=api_key)


def _rank_discovered_model(name: str) -> tuple[int, str]:
    """Rank discovered generateContent-capable models so fast general Flash/Hydrogen models come first."""
    low = name.lower()
    if "hydrogen" in low:
        return (0, low)
    if "flash" in low and "lite" not in low and "preview" not in low and "exp" not in low:
        return (1, low)
    if "flash" in low and "lite" not in low:
        return (2, low)
    if "flash-lite" in low:
        return (3, low)
    if "flash" in low:
        return (4, low)
    return (5, low)


def _discover_models_from_api(client: Any) -> list[str]:
    """Query client.models.list() once to discover exact active generateContent models on this API key."""
    global _DISCOVERED_MODELS_CACHE
    if _DISCOVERED_MODELS_CACHE is not None:
        return list(_DISCOVERED_MODELS_CACHE)

    discovered: list[str] = []
    try:
        for m in client.models.list():
            raw_name = str(getattr(m, "name", "") or "").strip()
            if not raw_name:
                continue
            short_name = raw_name.split("/")[-1]
            low = short_name.lower()
            if not low.startswith("gemini-"):
                continue
            if low == "gemini-pro" or any(bad in low for bad in _DISALLOWED_MODEL_SUBSTRINGS):
                continue
            actions = (
                getattr(m, "supported_actions", None)
                or getattr(m, "supported_generation_methods", None)
                or []
            )
            if actions:
                action_names = {str(a).lower() for a in actions}
                if not any("generatecontent" in a for a in action_names):
                    continue
            if short_name not in discovered:
                discovered.append(short_name)
    except Exception:
        discovered = []

    discovered.sort(key=_rank_discovered_model)
    _DISCOVERED_MODELS_CACHE = discovered
    return list(discovered)


def _is_transient_or_model_error(exc: Exception) -> bool:
    """Return True when a model call fails transiently or with a model-specific 400/5xx error."""
    if _is_auth_error(exc):
        return False
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "500",
            "502",
            "503",
            "504",
            "unavailable",
            "overloaded",
            "internal",
            "deadline",
            "timed out",
            "400",
            "invalid_argument",
            "not supported",
        )
    )


def _build_generate_config(
    types_mod: Any,
    model_name: str,
    response_schema: Any,
    system_instruction: str | None = None,
) -> Any:
    """Build GenerateContentConfig with low-latency ThinkingLevel on Gemini 3/4 models when supported."""
    kwargs: dict[str, Any] = {
        "response_mime_type": "application/json",
        "response_schema": response_schema,
    }
    if system_instruction:
        kwargs["system_instruction"] = system_instruction

    low_name = (model_name or "").lower()
    if (
        ("gemini-4" in low_name or "gemini-3" in low_name)
        and hasattr(types_mod, "ThinkingConfig")
        and hasattr(types_mod, "ThinkingLevel")
        and hasattr(types_mod.ThinkingLevel, "LOW")
    ):
        try:
            kwargs["thinking_config"] = types_mod.ThinkingConfig(
                thinking_level=types_mod.ThinkingLevel.LOW,
            )
        except Exception:
            pass

    return types_mod.GenerateContentConfig(**kwargs)


def _extract_response_json(response: Any) -> dict[str, Any]:
    """Safely extract and parse a JSON object from a google-genai GenerateContentResponse."""
    parsed_attr = getattr(response, "parsed", None)
    if isinstance(parsed_attr, dict):
        return parsed_attr

    raw_text = getattr(response, "text", None) or ""
    if not raw_text:
        candidates = getattr(response, "candidates", None) or []
        parts_text: list[str] = []
        for cand in candidates:
            content = getattr(cand, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                txt = getattr(part, "text", None)
                if txt:
                    parts_text.append(str(txt))
        raw_text = "\n".join(parts_text)

    cleaned = _strip_json_fences(str(raw_text))
    if not cleaned:
        raise ValueError("Gemini returned an empty response.")

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(cleaned[start : end + 1])
        else:
            raise

    if not isinstance(parsed, dict):
        raise ValueError("Gemini returned non-object JSON payload.")
    return parsed


def _run_with_model_fallback(
    api_key: str,
    call_fn: Any,
) -> tuple[Any, str]:
    """Run a Gemini call across active models, auto-failing over on 404, 429, or model/transient errors."""
    global _LAST_GEMINI_ERROR_DETAIL
    client = _make_gemini_client(api_key)
    tried: set[str] = set()
    queue = list(_candidate_models())
    discovered_checked = _DISCOVERED_MODELS_CACHE is not None
    last_exc: Exception | None = None

    while queue:
        model_name = queue.pop(0)
        if model_name in tried:
            continue
        tried.add(model_name)
        try:
            result = call_fn(client, model_name)
            _WORKING_MODEL_CACHE["multimodal"] = model_name
            _QUOTA_EXHAUSTED_MODELS.discard(model_name)
            _LAST_GEMINI_ERROR_DETAIL = ""
            return result, model_name
        except Exception as exc:
            last_exc = exc
            is_404 = _is_model_unavailable_error(exc)
            is_429 = _is_quota_exhausted_error(exc)
            is_retryable = is_404 or is_429 or _is_transient_or_model_error(exc)
            if is_retryable:
                if _WORKING_MODEL_CACHE.get("multimodal") == model_name:
                    _WORKING_MODEL_CACHE.pop("multimodal", None)
                if is_429:
                    _QUOTA_EXHAUSTED_MODELS.add(model_name)
                if not discovered_checked:
                    discovered_checked = True
                    live_models = _discover_models_from_api(client)
                    fresh_live = [
                        m for m in live_models
                        if m not in tried and m not in _QUOTA_EXHAUSTED_MODELS
                    ]
                    queue = fresh_live + [m for m in queue if m not in fresh_live]
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No active Gemini models available for this API key.")


def _strip_json_fences(raw_text: str) -> str:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _groq_chat_json(
    api_key: str,
    system_prompt: str,
    user_prompt: str,
) -> tuple[dict[str, Any], str]:
    """Call Groq OpenAI-compatible chat completions endpoint (stdlib urllib, zero extra deps)."""
    model_name = get_groq_text_model()
    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        f"{GROQ_API_BASE}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "SurplusLink-Mysuru/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=GROQ_TIMEOUT_SECONDS) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    choices = body.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")
    parsed = json.loads(_strip_json_fences(content) or "{}")
    if not isinstance(parsed, dict):
        raise ValueError("Groq returned non-object JSON payload.")
    return parsed, model_name


def _groq_transcribe_audio(
    api_key: str,
    audio_bytes: bytes,
    audio_mime: str = "audio/wav",
) -> tuple[str, str]:
    """Transcribe recorded audio via Groq Whisper REST endpoint using stdlib multipart/form-data."""
    model_name = get_groq_audio_model()
    ext_map = {
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/mpeg": "mp3",
        "audio/mp3": "mp3",
        "audio/webm": "webm",
        "audio/ogg": "ogg",
        "audio/mp4": "m4a",
        "audio/m4a": "m4a",
    }
    ext = ext_map.get((audio_mime or "").lower(), "wav")
    boundary = f"----SurplusLinkBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    def _add_field(name: str, value: str) -> None:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{value}\r\n".encode("utf-8"))

    _add_field("model", model_name)
    _add_field("response_format", "json")
    _add_field(
        "prompt",
        "Surplus food donation in Mysuru, India. May include English, Kannada, or Hindi dish names and meal counts.",
    )

    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        f'Content-Disposition: form-data; name="file"; filename="voice_note.{ext}"\r\n'.encode("utf-8")
    )
    chunks.append(f"Content-Type: {audio_mime or 'audio/wav'}\r\n\r\n".encode("utf-8"))
    chunks.append(audio_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        f"{GROQ_API_BASE}/audio/transcriptions",
        data=b"".join(chunks),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "SurplusLink-Mysuru/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=GROQ_TIMEOUT_SECONDS + 4) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    transcript = str(body.get("text") or "").strip()
    if not transcript:
        raise ValueError("Groq Whisper returned an empty transcript.")
    return transcript, model_name


def _detect_input_language(text: str) -> str:
    """Detect whether the donor note contains Kannada, Hindi, Kanglish, Hinglish, or English."""
    if any("\u0c80" <= ch <= "\u0cff" for ch in text):
        return "Kannada"
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "Hindi"
    lower = text.lower()
    if any(tok in lower for tok in ("oota", "gante", "anna", "bisi bele", "chitranna", "mosaranna", "koli", "akki", "bele")):
        return "Kanglish / English"
    if any(tok in lower for tok in ("ghante", "ghanta", "khana", "chawal", "roti", "sabzi", "sabji", "thali", "garam", "taiyar", "surakshit", "rashan")):
        return "Hinglish / English"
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
    """Offline fallback parser extracting dish, veg flag, perishability, quantity, and safe hours (English/Kannada/Hindi)."""
    cleaned = (text or "").strip().translate(INDIC_DIGITS)
    if not cleaned:
        return None

    lower = cleaned.lower()
    is_veg = not any(kw in lower or kw in cleaned for kw in NON_VEG_KEYWORDS)
    perish = _detect_perishability(cleaned)

    # Days or hours extraction (English, Kannada/Kanglish, Hindi/Hinglish)
    days_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:days|day|dina|din)\b", lower)
    if not days_match:
        days_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:ದಿನ|दिन)", cleaned)

    hours_match = re.search(
        r"(?:safe(?:\s+for)?\s+)?(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours|gante|ghante|ghanta)\b",
        lower,
    )
    if not hours_match:
        hours_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:ಗಂಟೆ|घंटे|घंटा|घन्टे)", cleaned)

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
        r"(\d+)\s*(?:boxes|box|plates|plate|portions|portion|servings|serving|meals|meal|packs|pack|packets|packet|bags|bag|cartons|carton|kg|kilo|kilos|trays|tray|handis|handi|vessels|vessel|oota|thali|thalis|dabba|dibba|ಊಟ|ಪ್ಲೇಟ್|ಬಾಕ್ಸ್|ಪ್ಯಾಕೆಟ್|ಕೆಜಿ|थाली|प्लेट|डिब्बा|पैकेट|किलो|केजी)",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not qty_match:
        for m in re.finditer(r"\b(\d+)\b", cleaned):
            after = cleaned[m.end() : m.end() + 14].lower()
            if not re.match(r"\s*(?:h|hr|hrs|hour|hours|day|days|gante|ghante|ghanta|dina|din|ಗಂಟೆ|ದಿನ|घंटे|घंटा|दिन)", after):
                qty_match = m
                break
    raw_num = int(qty_match.group(1)) if qty_match else 40
    if qty_match and ("tray" in lower or "ಟ್ರೇ" in cleaned or "ट्रे" in cleaned):
        quantity = raw_num * 20
    elif qty_match and ("handi" in lower or "vessel" in lower or "हांडी" in cleaned):
        quantity = raw_num * 35
    elif qty_match and ("kg" in lower or "kilo" in lower or "ಕೆಜಿ" in cleaned or "किलो" in cleaned or "केजी" in cleaned):
        quantity = raw_num * (8 if perish == "non_perishable" else 4)
    elif qty_match and ("bag" in lower or "carton" in lower):
        quantity = raw_num * 15
    else:
        quantity = raw_num
    quantity = max(1, min(600, quantity))

    # Kannada + Hindi Indic script glossary matching
    matched_dishes: list[str] = []
    generic_indic_terms = {"ಊಟ", "थाली", "खाना", "दाल", "चावल"}
    for term, en_label, dish_veg, dish_perish in INDIC_DISH_GLOSSARY:
        if term in cleaned:
            if term in generic_indic_terms and matched_dishes:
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
            r"(?:plates|boxes|portions|servings|meals|packs|packets|bags|cartons|trays|kg|kilo|oota|thali|thalis)\s+(?:of\s+)?([a-zA-Z0-9&\-\s]+?)(?:,|ready|taiyar|left|from|safe|surakshit|cooked|sealed|\bat\b|\d+\s*(?:h|hr|hrs|hour|day|gante|ghante|ghanta|din)|$)",
            cleaned,
            flags=re.IGNORECASE,
        )
        if dish_match and dish_match.group(1).strip(" .,-"):
            food_name = dish_match.group(1).strip(" .,-")
        else:
            stripped = re.sub(
                r"^(?:we have|about|around|namdu|namma|hamare|humare)?\s*\d+\s*(?:plates|boxes|portions|meals|packs|packets|bags|kg|kilo|oota|thali|thalis)?\s*(?:of\s+)?",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            stripped = re.split(
                r",|safe\s+for|surakshit|cooked\s+|ready\s+now|taiyar|\s+at\s+|\s+from\s+|\d+\s*(?:hr|hrs|hour|hours|day|days|gante|ghante|ghanta|din|ಗಂಟೆ|ದಿನ|घंटे|घंटा|दिन)",
                stripped,
                flags=re.IGNORECASE,
            )[0]
            food_name = stripped.strip(" .,-")

        has_non_latin_indic = any(
            ("\u0c80" <= ch <= "\u0cff") or ("\u0900" <= ch <= "\u097f")
            for ch in food_name
        )
        if not food_name or has_non_latin_indic:
            if perish == "non_perishable":
                food_name = "Sealed Dry Ration & Grain Packs"
            else:
                food_name = "Cooked Mysuru Surplus Meal" if is_veg else "Cooked Non-Veg Surplus Meal"
        else:
            food_name = " ".join(
                w.capitalize() if w.lower() not in ("and", "&", "of", "aur", "mattu") else ("&" if w.lower() in ("aur", "mattu") else w)
                for w in food_name.split()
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
) -> tuple[dict[str, Any], str]:
    """Call Google Gemini via shared model fallback to parse English/Kannada/Hindi text or food photo."""
    from google.genai import types

    parts: list[Any] = [
        types.Part.from_text(
            text=(
                "Extract surplus food details from this Mysuru donor note "
                "(English, Kannada, Kanglish, Hindi, or Hinglish):\n"
                f"{text or 'See attached food photo.'}"
            )
        )
    ]
    if image_bytes:
        parts.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

    schema = types.Schema(
        type=types.Type.OBJECT,
        properties={
            "food_name": types.Schema(type=types.Type.STRING),
            "is_veg": types.Schema(type=types.Type.BOOLEAN),
            "quantity": types.Schema(type=types.Type.INTEGER),
            "safe_hours": types.Schema(type=types.Type.NUMBER),
            "perishability_type": types.Schema(type=types.Type.STRING),
        },
        required=["food_name", "is_veg", "quantity", "safe_hours", "perishability_type"],
    )

    response, used_model = _run_with_model_fallback(
        api_key,
        lambda client, model_name: client.models.generate_content(
            model=model_name,
            contents=parts,
            config=_build_generate_config(types, model_name, schema, system_instruction=SYSTEM_PROMPT),
        ),
    )
    return _extract_response_json(response), used_model


def parse_surplus_intake(
    text: str,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Parse donor text/photo (EN/KN/HI) via 3-tier cascade: Gemini -> optional Groq backup -> instant local parser."""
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
            "provider": "local",
            "fallback_reason": "",
            "source": "manual_fallback",
            "message": "Enter a food description (English, Kannada, or Hindi), use Live Browser Dictation, or upload a photo.",
        }

    # Manual Offline / Local Mode skips all external cloud API calls immediately
    if offline_mode:
        local = _local_keyword_parse(cleaned_text)
        if local:
            out = _normalize_payload(
                local,
                source="offline_mode",
                detected_language=detected_lang,
                message=f"Offline / Local Mode — auto-filled instantly via built-in {detected_lang} parser. Review details and confirm safety below.",
            )
            out["provider"] = "local"
            out["fallback_reason"] = "offline_mode"
            return out
        return {
            "ok": False,
            "food_name": "",
            "is_veg": True,
            "quantity": 40,
            "safe_hours": 4.0,
            "perishability_type": "perishable",
            "detected_language": detected_lang,
            "provider": "local",
            "fallback_reason": "offline_mode",
            "source": "manual_fallback",
            "message": "Offline Mode is active (photo-only parsing requires cloud AI). Type a brief dish description or complete the form below.",
        }

    fallback_reason = ""
    gemini_key = _has_valid_gemini_key()

    # Tier 1: Google Gemini (skipped immediately when in circuit-breaker cooldown)
    if gemini_key:
        if is_gemini_in_cooldown():
            fallback_reason = _GEMINI_COOLDOWN_REASON or "cooldown"
        else:
            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(
                        _call_gemini_direct,
                        gemini_key,
                        cleaned_text,
                        image_bytes,
                        image_mime,
                    )
                    gemini_data, used_model = future.result(timeout=TIMEOUT_SECONDS)

                out = _normalize_payload(
                    gemini_data,
                    source="gemini_direct",
                    detected_language=detected_lang,
                    message=f"Auto-filled via Google Gemini ({used_model} · {detected_lang} intake). Review details and confirm safety below.",
                )
                out["model_used"] = used_model
                out["provider"] = "gemini"
                out["fallback_reason"] = ""
                return out
            except Exception as exc:
                fallback_reason = _trip_gemini_cooldown(exc)
    else:
        fallback_reason = "no_gemini_key"

    # Tier 2: Optional Groq Backup (JSON extraction for text notes)
    groq_key = _has_valid_groq_key()
    if groq_key and cleaned_text:
        try:
            groq_data, groq_model = _groq_chat_json(
                groq_key,
                SYSTEM_PROMPT,
                (
                    "Extract surplus food details from this Mysuru donor note "
                    "(English, Kannada, Kanglish, Hindi, or Hinglish) and return ONLY valid JSON:\n"
                    f"{cleaned_text}"
                ),
            )
            reason_note = (
                "Gemini paused in cooldown"
                if fallback_reason in ("quota_exhausted", "timeout", "auth_error", "unavailable", "cooldown")
                else "Gemini unavailable"
            )
            out = _normalize_payload(
                groq_data,
                source="groq_backup",
                detected_language=detected_lang,
                message=(
                    f"{reason_note} — auto-filled via Groq Backup ({groq_model} · {detected_lang}). "
                    "Review details and confirm safety below."
                ),
            )
            out["model_used"] = groq_model
            out["provider"] = "groq"
            out["fallback_reason"] = fallback_reason
            return out
        except Exception:
            pass

    # Tier 3: Instant Built-In Local Multilingual Parser
    local = _local_keyword_parse(cleaned_text)
    if local:
        hint_suffix = f" ({_LAST_GEMINI_ERROR_DETAIL})" if _LAST_GEMINI_ERROR_DETAIL else ""
        if fallback_reason == "quota_exhausted":
            prefix_msg = "Gemini quota reached (429) — auto-filled instantly via built-in"
        elif fallback_reason == "timeout":
            prefix_msg = f"Gemini timed out (>{TIMEOUT_SECONDS}s) — auto-filled instantly via built-in"
        elif fallback_reason == "auth_error":
            prefix_msg = f"Gemini key error{hint_suffix} — auto-filled instantly via built-in"
        elif fallback_reason == "no_gemini_key":
            prefix_msg = "Cloud AI key not configured (set GEMINI_API_KEY in Secrets) — auto-filled via built-in"
        else:
            prefix_msg = f"Gemini unavailable{hint_suffix} — auto-filled instantly via built-in"
        out = _normalize_payload(
            local,
            source="local_fallback",
            detected_language=detected_lang,
            message=f"{prefix_msg} {detected_lang} offline parser. Review details and confirm safety below.",
        )
        out["provider"] = "local"
        out["fallback_reason"] = fallback_reason
        return out

    return {
        "ok": False,
        "food_name": "",
        "is_veg": True,
        "quantity": 40,
        "safe_hours": 4.0,
        "perishability_type": "perishable",
        "detected_language": detected_lang,
        "provider": "local",
        "fallback_reason": fallback_reason,
        "source": "manual_fallback",
        "message": (
            "Photo-only intake needs Gemini Vision (currently unavailable or paused). "
            "Add a short dish note above or complete the confirmation form below."
        ),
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

    # Allow valid Kannada or Devanagari Hindi script names if they contain >= 3 script letters
    has_kannada = any("\u0c80" <= ch <= "\u0cff" for ch in cleaned)
    if has_kannada:
        kn_chars = [ch for ch in cleaned if "\u0c80" <= ch <= "\u0cff"]
        if len(kn_chars) >= 3:
            return True, "Valid Kannada food item name."
        return False, "Food name contains incomplete Kannada text. Pick a valid item below."

    has_hindi = any("\u0900" <= ch <= "\u097f" for ch in cleaned)
    if has_hindi:
        hi_chars = [ch for ch in cleaned if "\u0900" <= ch <= "\u097f"]
        if len(hi_chars) >= 3:
            return True, "Valid Hindi food item name."
        return False, "Food name contains incomplete Hindi text. Pick a valid item below."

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
    from google.genai import types

    prompt = (
        f"Validate whether this surplus food donation item name is a genuine, clear food dish or packaged food item "
        f"(category: {perishability_type}) for Mysuru, India (English, Kannada, or Hindi).\n"
        f"Input food name: '{food_name}'\n"
        "Reject gibberish, keyboard mash, test placeholders, random characters, non-food objects, or badly garbled typos. "
        "Always return 3 clean, realistic Mysuru food dish or packaged item suggestions (close corrections if it was a typo, or popular valid Mysuru items if gibberish)."
    )
    schema = types.Schema(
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
    )
    response, _ = _run_with_model_fallback(
        api_key,
        lambda client, model_name: client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=_build_generate_config(types, model_name, schema),
        ),
    )
    return _extract_response_json(response)


def validate_food_name_and_suggest(
    food_name: str,
    perishability_type: str = "perishable",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Strictly validate a food item name, blocking gibberish and returning 3 clickable valid suggestions."""
    cleaned = (food_name or "").strip()
    local_ok, local_reason = _heuristic_check_food_name(cleaned, perishability_type=perishability_type)
    local_suggestions = _pick_local_suggestions(cleaned, perishability_type=perishability_type)

    # Zero-quota fast-path 1: already confirmed valid by our Mysuru/Indian food lexicon or Indic script guard
    if local_ok:
        return {
            "is_valid": True,
            "reason": local_reason,
            "suggestions": local_suggestions[:3],
            "provider": "local",
            "source": "local_validator",
        }

    # Zero-quota fast-path 2: obvious tiny/numeric/repeated/keyboard-mash/placeholder gibberish
    lower = cleaned.lower()
    tokens = re.findall(r"[a-z]+", lower)
    obvious_mash = (
        len(cleaned) < 3
        or len(re.sub(r"[^a-zA-Z]", "", cleaned)) < 3
        or bool(re.search(r"(.)\1{3,}", lower))
        or any(
            tok in OBVIOUS_GIBBERISH_TOKENS or any(mash in tok for mash in KEYBOARD_MASH_SUBSTRINGS)
            for tok in tokens
        )
    )
    if obvious_mash or offline_mode:
        return {
            "is_valid": False,
            "reason": local_reason,
            "suggestions": local_suggestions[:3],
            "provider": "local",
            "source": "offline_mode" if offline_mode and not obvious_mash else "strict_local_guard",
        }

    def _merge_suggestions(raw_list: Any) -> list[str]:
        sugg = [str(s).strip() for s in (raw_list or []) if str(s).strip()][:3]
        if len(sugg) < 3:
            for fallback_item in local_suggestions:
                if fallback_item not in sugg:
                    sugg.append(fallback_item)
                if len(sugg) == 3:
                    break
        return sugg[:3]

    # Tier 1: Gemini for ambiguous unrecognized dish names or nuanced typos (skipped if in cooldown)
    gemini_key = _has_valid_gemini_key()
    if gemini_key and not is_gemini_in_cooldown():
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(_call_gemini_validate_food, gemini_key, cleaned, perishability_type)
                res = future.result(timeout=TIMEOUT_SECONDS)
            return {
                "is_valid": bool(res.get("is_valid", False)),
                "reason": str(res.get("reason") or ("Valid food item." if res.get("is_valid") else local_reason)),
                "suggestions": _merge_suggestions(res.get("suggestions")),
                "provider": "gemini",
                "source": "gemini_direct",
            }
        except Exception as exc:
            _trip_gemini_cooldown(exc)

    # Tier 2: Optional Groq Backup for ambiguous food names
    groq_key = _has_valid_groq_key()
    if groq_key:
        try:
            res, _ = _groq_chat_json(
                groq_key,
                (
                    "Validate whether an input is a genuine, clear food dish or packaged food item for Mysuru, India. "
                    'Return ONLY JSON: {"is_valid": boolean, "reason": string, "suggestions": [string, string, string]}. '
                    "Reject gibberish, keyboard mash, placeholders, or non-food items and always provide 3 valid Mysuru food suggestions."
                ),
                f"Category: {perishability_type}\nInput food name: '{cleaned}'",
            )
            return {
                "is_valid": bool(res.get("is_valid", False)),
                "reason": str(res.get("reason") or ("Valid food item." if res.get("is_valid") else local_reason)),
                "suggestions": _merge_suggestions(res.get("suggestions")),
                "provider": "groq",
                "source": "groq_backup",
            }
        except Exception:
            pass

    # Tier 3: Built-in local fuzzy validator
    return {
        "is_valid": local_ok,
        "reason": local_reason,
        "suggestions": local_suggestions[:3],
        "provider": "local",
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
    from google.genai import types

    prompt = (
        f"Recommend a conservative safe-to-eat / pickup window in hours for a Mysuru food rescue donation.\n"
        f"Dish/Item: {food_name}\n"
        f"Category: {perishability_type}\n"
        f"Diet: {'Vegetarian' if is_veg else 'Non-Vegetarian'}\n"
        f"Storage Mode: {storage_mode}\n"
        "For perishable cooked food return 1.5 to 6.0 hours. For non-perishable sealed dry goods return 24.0 to 72.0 hours. "
        "Provide a 1-sentence FSSAI-aware rationale. Human donor will review and approve."
    )
    schema = types.Schema(
        type=types.Type.OBJECT,
        properties={
            "suggested_hours": types.Schema(type=types.Type.NUMBER),
            "rationale": types.Schema(type=types.Type.STRING),
        },
        required=["suggested_hours", "rationale"],
    )
    response, _ = _run_with_model_fallback(
        api_key,
        lambda client, model_name: client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=_build_generate_config(types, model_name, schema),
        ),
    )
    return _extract_response_json(response)


def suggest_expiry_window(
    food_name: str,
    perishability_type: str = "perishable",
    storage_mode: str = "Hot Held (>60°C)",
    is_veg: bool = True,
    use_ai: bool = False,
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Recommend a safe expiry window (hours) with rationale for explicit human approval.

    Uses the zero-quota FSSAI rule advisor by default; when use_ai=True (and not offline_mode),
    cascades Gemini -> optional Groq backup -> FSSAI rule advisor.
    """
    fallback = _local_expiry_advice(food_name, perishability_type, storage_mode, is_veg)
    fallback["recommended_hours"] = fallback["suggested_hours"]
    fallback["provider"] = "local"
    fallback["fallback_reason"] = "offline_mode" if offline_mode else ""

    if not use_ai or offline_mode or not (food_name or "").strip():
        return fallback

    fallback_reason = ""
    gemini_key = _has_valid_gemini_key()
    if gemini_key and not is_gemini_in_cooldown():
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
                "recommended_hours": clamped,
                "rationale": str(res.get("rationale") or fallback["rationale"]),
                "provider": "gemini",
                "fallback_reason": "",
                "source": "gemini_direct",
            }
        except Exception as exc:
            fallback_reason = _trip_gemini_cooldown(exc)
    elif gemini_key:
        fallback_reason = _GEMINI_COOLDOWN_REASON or "cooldown"

    groq_key = _has_valid_groq_key()
    if groq_key:
        try:
            res, groq_model = _groq_chat_json(
                groq_key,
                (
                    "Recommend a conservative FSSAI-aligned safe-to-eat/pickup window in hours for a Mysuru food donation. "
                    'Return ONLY JSON: {"suggested_hours": number, "rationale": string}. '
                    "Perishable cooked food: 1.5 to 6.0 hours. Non-perishable sealed dry goods: 24.0 to 72.0 hours."
                ),
                (
                    f"Dish/Item: {food_name.strip()}\n"
                    f"Category: {perishability_type}\n"
                    f"Diet: {'Vegetarian' if is_veg else 'Non-Vegetarian'}\n"
                    f"Storage Mode: {storage_mode}"
                ),
            )
            raw_h = float(res.get("suggested_hours", fallback["suggested_hours"]))
            clamped = round(max(fallback["min_hours"], min(fallback["max_hours"], raw_h)) * 2.0) / 2.0
            return {
                **fallback,
                "suggested_hours": clamped,
                "recommended_hours": clamped,
                "rationale": str(res.get("rationale") or fallback["rationale"]),
                "provider": "groq",
                "model_used": groq_model,
                "fallback_reason": fallback_reason,
                "source": "groq_backup",
            }
        except Exception:
            pass

    fallback["fallback_reason"] = fallback_reason
    return fallback


# =============================================================================
# 3. SINGLE-CALL MULTIMODAL VOICE-TO-JSON INTAKE (ENGLISH / KANNADA / HINDI)
# =============================================================================
def _call_gemini_voice_extract(
    api_key: str,
    audio_bytes: bytes,
    audio_mime: str,
) -> tuple[dict[str, Any], str]:
    """Transcribe and extract structured surplus fields in ONE multimodal Gemini call."""
    from google.genai import types

    prompt = (
        "Listen carefully to this spoken Mysuru surplus food donation note. "
        "The speaker may use English, Kannada (ಕನ್ನಡ), Kanglish, Hindi (हिन्दी), or Hinglish. "
        "In a single JSON response, return:\n"
        "- transcript: accurate clean transcript of what was spoken\n"
        "- food_name: clear normalized English dish or packaged item name\n"
        "- is_veg: boolean (true for vegetarian, false for chicken/mutton/fish/egg/meat)\n"
        "- quantity: integer estimated adult meal portions (1 to 600)\n"
        "- safe_hours: number (2 to 6 for cooked perishable food; 24 to 72 for sealed non-perishable dry goods)\n"
        "- perishability_type: 'perishable' or 'non_perishable'"
    )
    schema = types.Schema(
        type=types.Type.OBJECT,
        properties={
            "transcript": types.Schema(type=types.Type.STRING),
            "food_name": types.Schema(type=types.Type.STRING),
            "is_veg": types.Schema(type=types.Type.BOOLEAN),
            "quantity": types.Schema(type=types.Type.INTEGER),
            "safe_hours": types.Schema(type=types.Type.NUMBER),
            "perishability_type": types.Schema(type=types.Type.STRING),
        },
        required=[
            "transcript",
            "food_name",
            "is_veg",
            "quantity",
            "safe_hours",
            "perishability_type",
        ],
    )
    parts = [
        types.Part.from_bytes(data=audio_bytes, mime_type=audio_mime or "audio/wav"),
        types.Part.from_text(text=prompt),
    ]
    response, used_model = _run_with_model_fallback(
        api_key,
        lambda client, model_name: client.models.generate_content(
            model=model_name,
            contents=parts,
            config=_build_generate_config(types, model_name, schema, system_instruction=SYSTEM_PROMPT),
        ),
    )
    return _extract_response_json(response), used_model


def transcribe_voice_intake(
    audio_bytes: bytes | None,
    audio_mime: str = "audio/wav",
    fallback_text: str = "",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Transcribe EN/KN/HI audio via 3-tier cascade: Gemini -> optional Groq Whisper + Llama -> local fallback."""
    if not audio_bytes and not fallback_text.strip():
        return {
            "ok": False,
            "transcript": "",
            "food_name": "",
            "is_veg": True,
            "quantity": 40,
            "safe_hours": 4.0,
            "perishability_type": "perishable",
            "detected_language": "None",
            "model_used": None,
            "provider": "local",
            "fallback_reason": "",
            "parsed": None,
            "source": "no_audio",
            "message": "Use the free Live Browser Dictation button above (English / Kannada / Hindi) or record an audio clip first.",
        }

    transcript = fallback_text.strip()

    if offline_mode:
        if transcript:
            parsed = parse_surplus_intake(text=transcript, offline_mode=True)
            return {
                **parsed,
                "transcript": transcript,
                "parsed": parsed,
                "model_used": None,
                "provider": "local",
                "fallback_reason": "offline_mode",
                "source": "offline_mode",
                "message": (
                    f"Offline / Local Mode — parsed \"{transcript}\" ({parsed.get('detected_language', 'Local')}) instantly."
                    if parsed.get("ok")
                    else f"Offline Mode: \"{transcript}\" — review and complete the fields below."
                ),
            }
        return {
            "ok": False,
            "transcript": "",
            "food_name": "",
            "is_veg": True,
            "quantity": 40,
            "safe_hours": 4.0,
            "perishability_type": "perishable",
            "detected_language": "Voice",
            "model_used": None,
            "provider": "local",
            "fallback_reason": "offline_mode",
            "parsed": None,
            "source": "offline_mode",
            "message": (
                "Offline / Local Mode is active — recorded audio clips require cloud transcription. "
                "Use the primary Live Browser Dictation button above (English / Kannada / Hindi — zero API quota) or switch off Offline Mode."
            ),
        }

    fallback_reason = ""
    if audio_bytes:
        # Tier 1: Google Gemini single-call multimodal audio-to-JSON
        gemini_key = _has_valid_gemini_key()
        if gemini_key:
            if is_gemini_in_cooldown():
                fallback_reason = _GEMINI_COOLDOWN_REASON or "cooldown"
            else:
                try:
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(_call_gemini_voice_extract, gemini_key, audio_bytes, audio_mime)
                        raw_voice, used_model = future.result(timeout=TIMEOUT_SECONDS)

                    transcript_out = str(raw_voice.get("transcript") or transcript).strip()
                    detected_lang = _detect_input_language(transcript_out) if transcript_out else "Voice"
                    normalized = _normalize_payload(
                        raw_voice,
                        source="gemini_voice",
                        detected_language=detected_lang,
                        message=(
                            f"Transcribed & auto-filled via Google Gemini ({used_model} · {detected_lang}): "
                            f"\"{transcript_out}\""
                            if transcript_out
                            else f"Voice note auto-filled via Google Gemini ({used_model})."
                        ),
                    )
                    normalized["model_used"] = used_model
                    normalized["provider"] = "gemini"
                    normalized["fallback_reason"] = ""
                    return {
                        **normalized,
                        "transcript": transcript_out,
                        "parsed": normalized,
                    }
                except Exception as exc:
                    fallback_reason = _trip_gemini_cooldown(exc)
        else:
            fallback_reason = "no_gemini_key"

        # Tier 2: Optional Groq Whisper audio transcription + Llama/Local structured extraction
        groq_key = _has_valid_groq_key()
        if groq_key:
            try:
                groq_transcript, whisper_model = _groq_transcribe_audio(groq_key, audio_bytes, audio_mime)
                parsed_groq = parse_surplus_intake(text=groq_transcript, offline_mode=False)
                if parsed_groq.get("ok"):
                    detected_lang = parsed_groq.get("detected_language") or _detect_input_language(groq_transcript)
                    msg = (
                        f"Transcribed via Groq Whisper Backup ({whisper_model} · {detected_lang}): "
                        f"\"{groq_transcript}\" — form auto-filled."
                    )
                    out = {
                        **parsed_groq,
                        "transcript": groq_transcript,
                        "parsed": parsed_groq,
                        "model_used": whisper_model,
                        "provider": "groq",
                        "fallback_reason": fallback_reason,
                        "source": "groq_whisper",
                        "message": msg,
                    }
                    return out
            except Exception:
                pass

        # Tier 3: If no fallback_text was supplied, return clean non-protobuf guidance toward Live Browser Dictation
        if not transcript:
            if fallback_reason == "quota_exhausted":
                err_msg = (
                    "Gemini Free Tier daily request quota was reached across active models (429). "
                    "Use the primary Live Browser Dictation button above (English / Kannada / Hindi — zero API quota), "
                    "add GROQ_API_KEY for cloud audio backup, or select a billing-enabled Gemini API key in Settings > Secrets."
                )
                src = "quota_exhausted"
            elif fallback_reason == "no_gemini_key":
                err_msg = (
                    "Audio captured, but no cloud audio API key is configured. "
                    "Use the primary Live Browser Dictation button above (English / Kannada / Hindi — zero API quota), "
                    "or configure GEMINI_API_KEY / GROQ_API_KEY in Settings > Secrets."
                )
                src = "missing_api_key"
            elif fallback_reason == "auth_error":
                err_msg = (
                    "Gemini API key check failed (403/invalid key). "
                    "Use the primary Live Browser Dictation button above (zero API quota) or check your key in Settings > Secrets."
                )
                src = "auth_error"
            elif fallback_reason == "timeout":
                err_msg = (
                    f"Cloud audio transcription timed out (>{TIMEOUT_SECONDS}s). "
                    "Use the primary Live Browser Dictation button above (English / Kannada / Hindi) or type your note."
                )
                src = "transcribe_timeout"
            else:
                hint_suffix = f" ({_LAST_GEMINI_ERROR_DETAIL})" if _LAST_GEMINI_ERROR_DETAIL else ""
                err_msg = (
                    f"Cloud audio transcription could not reach Gemini{hint_suffix}. "
                    "Use the primary Live Browser Dictation button above (English / Kannada / Hindi — zero API quota) or type your note."
                )
                src = "transcribe_error"

            return {
                "ok": False,
                "transcript": "",
                "food_name": "",
                "is_veg": True,
                "quantity": 40,
                "safe_hours": 4.0,
                "perishability_type": "perishable",
                "detected_language": "Voice",
                "model_used": None,
                "provider": "local",
                "fallback_reason": fallback_reason,
                "parsed": None,
                "source": src,
                "message": err_msg,
            }

    parsed = parse_surplus_intake(text=transcript, offline_mode=False)
    msg = (
        f"Transcribed ({parsed.get('detected_language', 'English/Kannada/Hindi')}): \"{transcript}\" — form auto-filled."
        if parsed.get("ok")
        else f"Transcribed text: \"{transcript}\" — review and complete the fields below."
    )
    return {
        **parsed,
        "transcript": transcript,
        "parsed": parsed,
        "model_used": parsed.get("model_used"),
        "provider": parsed.get("provider", "local"),
        "fallback_reason": fallback_reason or parsed.get("fallback_reason", ""),
        "source": "fallback_text",
        "message": msg,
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
    combined = f"{text or ''} {container_hint or ''}".strip().translate(INDIC_DIGITS)
    lower = combined.lower()

    m_tray = re.search(r"(\d+)\s*(?:(?:large|full|big|steel|catering|deep|buffet|medium|half)\s+)*(?:trays|tray|ಟ್ರೇ|ट्रे)", lower)
    m_handi = re.search(r"(\d+)\s*(?:(?:large|big|steel|heavy|catering|medium)\s+)*(?:handis|handi|degchis|degchi|vessels|vessel|pots|pot|drums|drum|हांडी)", lower)
    m_kg = re.search(r"(\d+(?:\.\d+)?)\s*(?:kg|kgs|kilo|kilos|ಕೆಜಿ|किलो|केजी)", lower)
    m_bag = re.search(r"(\d+)\s*(?:(?:large|big|sealed|dry|bulk|medium|small)\s+)*(?:bags|bag|sacks|sack|cartons|carton|boxes|box|packs|pack|packets|packet|पैकेट|डिब्बा)", lower)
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
    from google.genai import types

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

    schema = types.Schema(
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
    )
    response, _ = _run_with_model_fallback(
        api_key,
        lambda client, model_name: client.models.generate_content(
            model=model_name,
            contents=parts,
            config=_build_generate_config(types, model_name, schema),
        ),
    )
    return _extract_response_json(response)


def estimate_portions_from_input(
    text: str = "",
    container_hint: str = "",
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    perishability_type: str = "perishable",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Estimate meal portion count & confidence range via 3-tier cascade: Gemini Vision -> Groq -> local vessel heuristic."""
    fallback = _local_portion_estimate(
        text=text,
        container_hint=container_hint,
        perishability_type=perishability_type,
    )
    fallback["provider"] = "local"
    fallback["fallback_reason"] = "offline_mode" if offline_mode else ""

    if offline_mode:
        fallback["source"] = "offline_mode"
        return fallback

    def _normalize_est(res: dict[str, Any], source: str, provider: str, model_used: str = "", fb_reason: str = "") -> dict[str, Any]:
        est = max(5, min(600, int(res.get("estimated_portions", fallback["estimated_portions"]))))
        lo = max(5, min(est, int(res.get("min_portions", max(5, int(est * 0.85))))))
        hi = max(est, min(600, int(res.get("max_portions", min(600, int(est * 1.15))))))
        conf = str(res.get("confidence", "Medium"))
        if conf not in ("High", "Medium", "Estimated"):
            conf = "Medium"
        out_d: dict[str, Any] = {
            "ok": True,
            "estimated_portions": est,
            "min_portions": lo,
            "max_portions": hi,
            "confidence": conf,
            "vessel_summary": str(res.get("vessel_summary") or fallback["vessel_summary"]),
            "reasoning": str(res.get("reasoning") or fallback["reasoning"]),
            "source": source,
            "provider": provider,
            "fallback_reason": fb_reason,
        }
        if model_used:
            out_d["model_used"] = model_used
        return out_d

    fallback_reason = ""
    gemini_key = _has_valid_gemini_key()
    if gemini_key and (image_bytes or text.strip() or container_hint.strip()):
        if is_gemini_in_cooldown():
            fallback_reason = _GEMINI_COOLDOWN_REASON or "cooldown"
        else:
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
                return _normalize_est(
                    res,
                    source="gemini_vision" if image_bytes else "gemini_direct",
                    provider="gemini",
                )
            except Exception as exc:
                fallback_reason = _trip_gemini_cooldown(exc)

    groq_key = _has_valid_groq_key()
    if groq_key and (text.strip() or container_hint.strip()):
        try:
            res, groq_model = _groq_chat_json(
                groq_key,
                (
                    "Estimate realistic adult Indian meal portions (1 cooked meal ~ 400g) from a surplus food description and container hint. "
                    'Return ONLY JSON: {"estimated_portions": int, "min_portions": int, "max_portions": int, '
                    '"confidence": "High"|"Medium"|"Estimated", "vessel_summary": string, "reasoning": string}.'
                ),
                (
                    f"Category: {perishability_type}\n"
                    f"Description: {text.strip() or 'Not provided'}\n"
                    f"Container/Vessel Hint: {container_hint.strip() or 'Not provided'}"
                ),
            )
            return _normalize_est(
                res,
                source="groq_backup",
                provider="groq",
                model_used=groq_model,
                fb_reason=fallback_reason,
            )
        except Exception:
            pass

    fallback["fallback_reason"] = fallback_reason
    return fallback


# =============================================================================
# 5. FREE IN-BROWSER WEB SPEECH API LIVE DICTATION (EN-IN / KN-IN / HI-IN)
# =============================================================================
def build_browser_voice_dictation_html(theme_mode: str = "light") -> str:
    """Build a zero-cost Web Speech API dictation widget for English, Kannada, and Hindi (zero innerHTML)."""
    is_dark = theme_mode == "dark"
    bg_card = "#111827" if is_dark else "#F8FAFC"
    bg_box = "#0B1120" if is_dark else "#FFFFFF"
    border = "#334155" if is_dark else "#CBD5E1"
    ink = "#F8FAFC" if is_dark else "#111827"
    muted = "#94A3B8" if is_dark else "#475569"
    accent = "#38BDF8" if is_dark else "#059669"
    accent_ink = "#0B1120" if is_dark else "#FFFFFF"
    danger = "#EF4444" if is_dark else "#DC2626"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    background: transparent;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    color: {ink};
  }}
  .sl-mic-card {{
    background: {bg_card};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 12px;
    transition: border-color 0.2s ease;
  }}
  .sl-mic-card.listening {{
    border-color: {danger};
    box-shadow: 0 0 0 2px rgba(220, 38, 38, 0.18);
  }}
  .sl-mic-top {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 8px;
  }}
  .sl-mic-title {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.03em;
    text-transform: uppercase;
    color: {ink};
  }}
  .sl-mic-badge {{
    font-size: 11px;
    font-weight: 700;
    padding: 2px 8px;
    border-radius: 6px;
    border: 1px solid {border};
    background: {bg_box};
    color: {muted};
  }}
  .sl-mic-badge.live {{
    color: {danger};
    border-color: {danger};
  }}
  .sl-mic-controls {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-bottom: 8px;
  }}
  .sl-mic-select {{
    min-height: 44px;
    padding: 0 10px;
    border-radius: 8px;
    border: 1px solid {border};
    background: {bg_box};
    color: {ink};
    font-size: 13px;
    font-weight: 600;
    flex: 1 1 155px;
  }}
  .sl-mic-btn {{
    min-height: 48px;
    padding: 0 14px;
    border-radius: 8px;
    border: 1px solid {accent};
    background: {accent};
    color: {accent_ink};
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
    flex: 1 1 165px;
  }}
  .sl-mic-btn.recording {{
    background: {danger};
    border-color: {danger};
    color: #FFFFFF;
  }}
  .sl-mic-btn-sec {{
    min-height: 44px;
    padding: 0 12px;
    border-radius: 8px;
    border: 1px solid {border};
    background: {bg_box};
    color: {ink};
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }}
  .sl-mic-out {{
    width: 100%;
    min-height: 44px;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid {border};
    background: {bg_box};
    color: {ink};
    font-size: 13px;
    line-height: 1.45;
    margin-bottom: 8px;
    word-break: break-word;
  }}
  .sl-mic-actions {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
  }}
  .sl-mic-status {{
    font-size: 12px;
    color: {muted};
    flex: 1 1 180px;
  }}
  .sl-mic-btn-group {{
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }}
</style>
</head>
<body>
<div class="sl-mic-card" id="mic-card">
  <div class="sl-mic-top">
    <span class="sl-mic-title">Free Live Browser Dictation (English / Kannada / Hindi)</span>
    <span class="sl-mic-badge" id="mic-badge">READY</span>
  </div>
  <div class="sl-mic-controls">
    <select class="sl-mic-select" id="mic-lang" aria-label="Dictation language">
      <option value="en-IN">English (India)</option>
      <option value="kn-IN">Kannada (ಕನ್ನಡ)</option>
      <option value="hi-IN">Hindi (हिन्दी)</option>
    </select>
    <button type="button" class="sl-mic-btn" id="mic-toggle">Start Live Dictation</button>
  </div>
  <div class="sl-mic-out" id="mic-out">Tap Start Live Dictation and speak your surplus items, portions, and safe hours.</div>
  <div class="sl-mic-actions">
    <span class="sl-mic-status" id="mic-status">Works free in Chrome / Edge / Android without API quota.</span>
    <div class="sl-mic-btn-group">
      <button type="button" class="sl-mic-btn-sec" id="mic-send">Send to Note</button>
      <button type="button" class="sl-mic-btn-sec" id="mic-copy">Copy</button>
    </div>
  </div>
</div>
<script>
(function() {{
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  const card = document.getElementById("mic-card");
  const badge = document.getElementById("mic-badge");
  const langEl = document.getElementById("mic-lang");
  const toggleBtn = document.getElementById("mic-toggle");
  const outEl = document.getElementById("mic-out");
  const statusEl = document.getElementById("mic-status");
  const sendBtn = document.getElementById("mic-send");
  const copyBtn = document.getElementById("mic-copy");

  let recognition = null;
  let isListening = false;
  let finalText = "";

  function pushToParentTextarea(textValue) {{
    if (!textValue) return false;
    try {{
      const pDoc = window.parent && window.parent.document;
      if (!pDoc) return false;
      const areas = pDoc.querySelectorAll("textarea");
      let target = null;
      for (let i = 0; i < areas.length; i++) {{
        const aria = (areas[i].getAttribute("aria-label") || "").toLowerCase();
        const ph = (areas[i].getAttribute("placeholder") || "").toLowerCase();
        if (
          aria.indexOf("surplus food note") !== -1
          || aria.indexOf("describe surplus") !== -1
          || ph.indexOf("pulao") !== -1
        ) {{
          target = areas[i];
          break;
        }}
      }}
      if (!target && areas.length > 0) target = areas[0];
      if (!target) return false;
      const setter = Object.getOwnPropertyDescriptor(window.parent.HTMLTextAreaElement.prototype, "value").set;
      setter.call(target, textValue);
      target.dispatchEvent(new Event("input", {{ bubbles: true }}));
      target.dispatchEvent(new Event("change", {{ bubbles: true }}));
      target.focus();
      return true;
    }} catch (_err) {{
      return false;
    }}
  }}

  function copyText(textValue) {{
    if (!textValue) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {{
      navigator.clipboard.writeText(textValue).then(function() {{
        statusEl.textContent = "Transcript copied! Paste into the surplus description box above.";
      }}).catch(function() {{
        statusEl.textContent = "Select the transcript text above and paste it into the description box.";
      }});
    }} else {{
      statusEl.textContent = "Select the transcript text above and paste it into the description box.";
    }}
  }}

  if (!SpeechRec) {{
    badge.textContent = "UNSUPPORTED";
    toggleBtn.disabled = true;
    statusEl.textContent = "Live browser dictation is unavailable in this browser. Use the audio recorder below.";
  }} else {{
    toggleBtn.addEventListener("click", function() {{
      if (isListening && recognition) {{
        recognition.stop();
        return;
      }}
      finalText = "";
      recognition = new SpeechRec();
      recognition.lang = langEl.value || "en-IN";
      recognition.continuous = true;
      recognition.interimResults = true;

      recognition.onstart = function() {{
        isListening = true;
        card.classList.add("listening");
        badge.classList.add("live");
        badge.textContent = "LISTENING";
        toggleBtn.classList.add("recording");
        toggleBtn.textContent = "Stop Dictation";
        statusEl.textContent = "Listening (" + recognition.lang + ") — speak clearly now...";
      }};

      recognition.onresult = function(ev) {{
        let interim = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {{
          const chunk = ev.results[i][0].transcript;
          if (ev.results[i].isFinal) {{
            finalText += (finalText ? " " : "") + chunk.trim();
          }} else {{
            interim += chunk;
          }}
        }}
        const combined = (finalText + (interim ? " " + interim : "")).trim();
        if (combined) {{
          outEl.textContent = combined;
        }}
      }};

      recognition.onerror = function(ev) {{
        statusEl.textContent = "Microphone status: " + (ev.error || "unavailable") + ". Check mic permission or use audio clip below.";
      }};

      recognition.onend = function() {{
        isListening = false;
        card.classList.remove("listening");
        badge.classList.remove("live");
        badge.textContent = finalText ? "CAPTURED" : "READY";
        toggleBtn.classList.remove("recording");
        toggleBtn.textContent = "Start Live Dictation";
        const captured = (finalText || outEl.textContent || "").trim();
        if (captured && finalText) {{
          const synced = pushToParentTextarea(captured);
          statusEl.textContent = synced
            ? "Sent directly to the Surplus Description box! Tap Auto-Fill Details below."
            : "Captured! Tap Copy and paste into the Surplus Description box above.";
        }}
      }};

      try {{
        recognition.start();
      }} catch (_e) {{
        statusEl.textContent = "Could not start browser microphone. Use the recorded voice input below.";
      }}
    }});
  }}

  sendBtn.addEventListener("click", function() {{
    const txt = (finalText || "").trim();
    if (!txt) {{
      statusEl.textContent = "Record a short phrase first before sending.";
      return;
    }}
    const ok = pushToParentTextarea(txt);
    statusEl.textContent = ok
      ? "Applied to Surplus Description! Click Auto-Fill Details with Gemini AI."
      : "Direct fill blocked by browser iframe policy — tap Copy and paste above.";
  }});

  copyBtn.addEventListener("click", function() {{
    const txt = (finalText || "").trim();
    if (!txt) {{
      statusEl.textContent = "Record a short phrase first before copying.";
      return;
    }}
    copyText(txt);
  }});
}})();
</script>
</body>
</html>"""


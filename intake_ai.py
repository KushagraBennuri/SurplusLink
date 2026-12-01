"""OpenRouter AI food intake parser (OpenAI-compatible chat completions + vision),
Web Speech API Kannada/English/Hindi live dictation, strict gibberish food-name blocker,
dish-aware expiry advisor, and photo/container portion estimation (with 8s timeout and offline fallbacks).
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
from typing import Any
import urllib.error
import urllib.request

TIMEOUT_SECONDS = 8
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

_LAST_OPENROUTER_ERROR: str = ""

KANNADA_SAMPLE_NOTE = (
    "ನಮ್ಮ ಹೋಟೆಲ್‌ನಲ್ಲಿ 60 ಊಟ ಬಿಸಿ ಬಿಸಿ ಬಿಸಿಬೇಳೆ ಬಾತ್ ಮತ್ತು ಅನ್ನ ಸಾಂಬಾರ್ ಇದೆ, 3 ಗಂಟೆ ಸುರಕ್ಷಿತ"
)

HINDI_SAMPLE_NOTE = (
    "हमारे किचन में 50 प्लेट गरम वेज पुलाव और दाल तड़का तैयार है, 4 घंटे तक सुरक्षित है"
)

from db import FSSAI_ALLERGENS, normalize_allergens

SYSTEM_PROMPT = (
    "You extract surplus food donation details for Mysuru hotels, canteens, caterers, and grocery donors. "
    "Inputs may be in English, Kannada script (ಕನ್ನಡ), Kanglish (romanized Kannada), Hindi script (हिन्दी), or Hinglish (romanized Hindi), plus optional food photos. "
    "Always translate and normalize food_name into clear, natural English (e.g., 'Bisi Bele Bath & Rice Sambar', 'Veg Pulao & Dal Tadka', or 'Sealed Sona Masoori Rice Bags'). "
    "Return ONLY valid JSON matching these exact keys: "
    '{"food_name": string, "is_veg": boolean, "quantity": integer, "safe_hours": number, "perishability_type": "perishable" | "non_perishable", '
    '"allergens": array of strings from ["Dairy / Milk", "Peanuts", "Tree Nuts", "Gluten / Wheat", "Soy", "Sesame", "Mustard", "Egg", "Fish & Shellfish"], '
    '"allergen_notes": string}. '
    "Identify likely FSSAI/Indian food allergens from the dish, ingredients, or photo (e.g., paneer/curd/ghee/payasa -> 'Dairy / Milk', chapati/naan/poori/wheat/biscuits -> 'Gluten / Wheat', kurma/cashew/almond -> 'Tree Nuts', peanut/chikki -> 'Peanuts', sambar/chitranna/puliyogare tempering -> 'Mustard', egg dishes -> 'Egg', fish/prawn -> 'Fish & Shellfish'). "
    "Put cross-contamination warnings or other regional allergens (e.g., 'Prepared in shared cashew kitchen' or 'Contains coconut/hing') in allergen_notes, or '' if none. "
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


def get_openrouter_base_url() -> str:
    """Return configured OpenRouter API base URL (without trailing slash)."""
    configured = _get_secret("OPENROUTER_BASE_URL") or OPENROUTER_BASE_URL
    return configured.rstrip("/")


def get_openrouter_api_key() -> str:
    """Return configured OPENROUTER_API_KEY from Streamlit secrets or environment, or empty string."""
    key = _get_secret("OPENROUTER_API_KEY")
    if key and not any(tok in key.upper() for tok in ("YOUR_OPENROUTER", "MY_OPENROUTER", "YOUR_API_KEY")):
        return key
    return ""


def _parse_model_list(raw_value: str) -> list[str]:
    """Parse one or more comma/semicolon/newline-separated OpenRouter model IDs without guessing defaults."""
    models: list[str] = []
    for part in re.split(r"[,;\n]+", raw_value or ""):
        candidate = part.strip().strip('"').strip("'")
        if not candidate:
            continue
        if any(tok in candidate.upper() for tok in ("YOUR_OPENROUTER", "CHOOSE_MODEL")):
            continue
        if candidate not in models:
            models.append(candidate)
    return models


def get_openrouter_models() -> list[str]:
    """Return ordered OpenRouter candidate models from OPENROUTER_MODEL and OPENROUTER_FALLBACK_MODELS."""
    primary_list = _parse_model_list(_get_secret("OPENROUTER_MODEL"))
    backup_list = _parse_model_list(_get_secret("OPENROUTER_FALLBACK_MODELS"))
    ordered: list[str] = []
    for model in [*primary_list, *backup_list]:
        if model not in ordered:
            ordered.append(model)
    return ordered


def get_openrouter_model() -> str:
    """Return primary OPENROUTER_MODEL from Streamlit secrets or environment (never guesses a default)."""
    models = get_openrouter_models()
    return models[0] if models else ""


def get_openrouter_status() -> dict[str, Any]:
    """Return current OpenRouter configuration and last-error status without exposing secrets."""
    has_key = bool(get_openrouter_api_key())
    models = get_openrouter_models()
    model_name = models[0] if models else ""
    return {
        "configured": has_key and bool(models),
        "api_key_configured": has_key,
        "model_configured": bool(models),
        "model": model_name,
        "models": models,
        "fallback_models": models[1:],
        "base_url": get_openrouter_base_url(),
        "timeout_seconds": TIMEOUT_SECONDS,
        "last_error": _LAST_OPENROUTER_ERROR,
    }


def list_openrouter_models(
    api_key: str | None = None,
    timeout: int = TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Query OpenRouter's /models endpoint and return model metadata for selection."""
    headers = {
        "User-Agent": "SurplusLink-Mysuru/1.0",
    }
    key = api_key if api_key is not None else get_openrouter_api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(
        f"{get_openrouter_base_url()}/models",
        headers=headers,
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    models: list[dict[str, Any]] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        arch = item.get("architecture") or {}
        models.append(
            {
                "id": str(item["id"]),
                "name": str(item.get("name") or item["id"]),
                "input_modalities": list(arch.get("input_modalities") or []),
                "context_length": item.get("context_length"),
                "pricing": item.get("pricing") or {},
            }
        )
    return models


def _strip_json_fences(raw_text: str) -> str:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _extract_openrouter_json(body: dict[str, Any]) -> dict[str, Any]:
    """Extract and parse a JSON object from an OpenAI-compatible chat completions payload."""
    choices = body.get("choices") or []
    content_raw: Any = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content_raw = msg.get("content") or ""

    if isinstance(content_raw, list):
        text_parts: list[str] = []
        for part in content_raw:
            if isinstance(part, dict) and part.get("type") == "text":
                text_parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                text_parts.append(part)
        content_str = "\n".join(text_parts)
    else:
        content_str = str(content_raw or "")

    cleaned = _strip_json_fences(content_str)
    if not cleaned:
        raise ValueError("OpenRouter returned an empty response.")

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
        raise ValueError("OpenRouter returned non-object JSON payload.")
    return parsed


def _sanitize_openrouter_error(exc: Exception) -> str:
    """Return concise, secret-free diagnostic summary for fallback messages."""
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower():
        return f"request timed out after {TIMEOUT_SECONDS}s"

    detail = ""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            err_body = exc.read().decode("utf-8", errors="ignore")
            err_json = json.loads(err_body)
            err_obj = err_json.get("error") if isinstance(err_json, dict) else None
            if isinstance(err_obj, dict) and err_obj.get("message"):
                detail = f"{exc.code} {err_obj['message']}"
            else:
                detail = f"{exc.code} {exc.reason}"
        except Exception:
            detail = f"{exc.code} {exc.reason}"
    else:
        detail = str(exc) or exc.__class__.__name__

    cleaned = re.sub(r"\s+", " ", detail).strip()
    cleaned = re.sub(r"sk-or-[A-Za-z0-9_\-]{8,}", "[redacted-key]", cleaned)
    cleaned = re.sub(r"Bearer\s+\S+", "Bearer [redacted]", cleaned, flags=re.IGNORECASE)
    if len(cleaned) > 140:
        cleaned = cleaned[:137].rstrip() + "..."
    return cleaned or exc.__class__.__name__


def _classify_openrouter_error(exc: Exception, had_image: bool = False) -> tuple[str, str]:
    """Classify OpenRouter failure into (fallback_reason, sanitized_hint)."""
    global _LAST_OPENROUTER_ERROR
    hint = _sanitize_openrouter_error(exc)
    _LAST_OPENROUTER_ERROR = hint
    low = hint.lower()
    url_reason = getattr(exc, "reason", None)

    if isinstance(exc, (TimeoutError, socket.timeout)) or isinstance(url_reason, (TimeoutError, socket.timeout)) or "timed out" in low:
        return "timeout", hint
    if any(
        tok in low
        for tok in (
            "401",
            "403",
            "unauthorized",
            "authentication",
            "no auth",
            "invalid api key",
            "invalid key",
            "invalid_api_key",
            "invalid credentials",
        )
    ):
        return "auth_error", hint
    if any(tok in low for tok in ("429", "rate limit", "rate-limit", "quota", "credits", "402")):
        return "quota_exhausted", hint
    if had_image and any(tok in low for tok in ("image", "vision", "multimodal", "modality", "does not support")):
        return "vision_unsupported", hint
    return "unavailable", hint


def _build_openrouter_user_content(
    prompt_text: str,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
) -> str | list[dict[str, Any]]:
    """Build text-only or multimodal image_url content block for OpenRouter chat completions."""
    if not image_bytes:
        return prompt_text
    mime = (image_mime or "image/jpeg").strip() or "image/jpeg"
    b64 = base64.b64encode(image_bytes).decode("ascii")
    return [
        {"type": "text", "text": prompt_text},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
    ]


def _openrouter_chat_json(
    api_key: str,
    model_name: str,
    system_prompt: str,
    user_content: str | list[dict[str, Any]],
    timeout: int = TIMEOUT_SECONDS,
) -> tuple[dict[str, Any], str]:
    """Call OpenRouter OpenAI-compatible /chat/completions endpoint via stdlib urllib with 8s timeout."""
    global _LAST_OPENROUTER_ERROR

    def _post(include_response_format: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.1,
        }
        if include_response_format:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            f"{get_openrouter_base_url()}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://surpluslink-mysuru.local",
                "X-Title": "SurplusLink Mysuru",
                "User-Agent": "SurplusLink-Mysuru/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        body = _post(include_response_format=True)
    except urllib.error.HTTPError as http_err:
        if http_err.code in (400, 404, 422):
            raw_msg = http_err.read().decode("utf-8", errors="ignore")
            if "response_format" in raw_msg.lower() or "json_object" in raw_msg.lower():
                body = _post(include_response_format=False)
            else:
                raise urllib.error.HTTPError(
                    http_err.url,
                    http_err.code,
                    raw_msg or http_err.reason,
                    http_err.headers,
                    None,
                ) from None
        else:
            raise

    parsed = _extract_openrouter_json(body)
    _LAST_OPENROUTER_ERROR = ""
    used_model = str(body.get("model") or model_name)
    return parsed, used_model


def _openrouter_chat_with_failover(
    api_key: str,
    model_names: list[str],
    system_prompt: str,
    user_content: str | list[dict[str, Any]],
    timeout: int = TIMEOUT_SECONDS,
    had_image: bool = False,
) -> tuple[dict[str, Any], str]:
    """Try configured OpenRouter models in order, switching to the next on timeout/transient/model errors."""
    candidates = [m for m in model_names if m]
    if not candidates:
        raise ValueError("No OpenRouter models configured.")

    last_exc: Exception | None = None
    for candidate_model in candidates:
        try:
            return _openrouter_chat_json(
                api_key=api_key,
                model_name=candidate_model,
                system_prompt=system_prompt,
                user_content=user_content,
                timeout=timeout,
            )
        except Exception as exc:
            last_exc = exc
            reason, _ = _classify_openrouter_error(exc, had_image=had_image)
            # Stop immediately on API-key authentication errors rather than hammering backup models.
            if reason == "auth_error":
                raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("OpenRouter failover failed without an exception.")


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


ALLERGEN_KEYWORD_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Dairy / Milk",
        (
            "paneer", "curd", "mosaranna", "mosaru", "dahi", "ghee", "butter", "milk", "cheese",
            "cream", "kheer", "payasa", "payasam", "raita", "lassi", "buttermilk", "gulab jamun",
            "mysore pak", "rasmalai", "khoya", "mawa", "ಪನೀರ್", "ಮೊಸರನ್ನ", "ಮೊಸರು", "ತುಪ್ಪ",
            "ಹಾಲು", "ಪಾಯಸ", "पनीर", "दही", "घी", "दूध", "खीर", "रायता",
        ),
    ),
    (
        "Peanuts",
        (
            "peanut", "peanuts", "groundnut", "groundnuts", "chikki", "kadlekai", "shengdana",
            "moongfali", "mungfali", "ಶೇಂಗಾ", "ಕಡಲೆಕಾಯಿ", "मूंगफली", "चिक्की",
        ),
    ),
    (
        "Tree Nuts",
        (
            "cashew", "cashews", "almond", "almonds", "badam", "kaju", "pistachio", "pista",
            "walnut", "kurma", "korma", "dry fruit", "dry fruits", "nut ", "nuts",
            "ಗೋಡಂಬಿ", "ಬಾದಾಮಿ", "काजू", "बादाम",
        ),
    ),
    (
        "Gluten / Wheat",
        (
            "wheat", "gluten", "atta", "maida", "rava", "sooji", "suji", "chapati", "chapathi",
            "roti", "naan", "parotta", "paratha", "poori", "puri", "phulka", "bread", "bun",
            "sandwich", "puff", "samosa", "biscuit", "biscuits", "cookies", "rusk", "noodles",
            "pasta", "vermicelli", "semiya", "khara bath", "kesari bath", "upma", "uppittu",
            "halwa", "jalebi", "gulab jamun", "ಚಪಾತಿ", "ಪೂರಿ", "ಗೋಧಿ", "ಬಿಸ್ಕತ್ತು", "ರವೆ",
            "रोटी", "पूरी", "आटा", "बिस्कुट", "बिस्किट", "पराठा", "नान", "सूजी", "हलवा",
        ),
    ),
    ("Soy", ("soy", "soya", "tofu", "soybean", "soybeans", "manchurian", "ಸೋಯಾ", "सोया")),
    ("Sesame", ("sesame", "til", "gingelly", "ellu", "ಎಳ್ಳು", "तिल")),
    (
        "Mustard",
        (
            "mustard", "rai", "sasuve", "sarson", "sambar", "rasam", "chitranna", "puliyogare",
            "bisi bele", "bisibelebath", "ಸಾಸಿವೆ", "ಸಾಂಬಾರ್", "ಚಿತ್ರಾನ್ನ", "ಪುಳಿಯೋಗರೆ",
            "ಬಿಸಿಬೇಳೆ ಬಾತ್", "सरसों", "राई",
        ),
    ),
    ("Egg", ("egg", "eggs", "omelette", "bhurji", "motte", "anda", "andaa", "ಮೊಟ್ಟೆ", "अंडा", "अंडे")),
    (
        "Fish & Shellfish",
        ("fish", "prawn", "prawns", "shrimp", "crab", "seafood", "shellfish", "meenu", "machli", "ಮೀನು", "ಮೀನಿನ", "मछली"),
    ),
)


def infer_allergens_from_food(
    food_name: str = "",
    notes_text: str = "",
) -> tuple[list[str], str]:
    """Deterministically infer likely FSSAI/Indian allergens and custom notes from dish name and intake text."""
    combined = f"{food_name or ''} {notes_text or ''}".strip()
    lower = combined.lower()
    detected: list[str] = []

    negated_allergens: set[str] = set()
    if re.search(r"\b(?:no|without|free of)\s+(?:peanuts?|groundnuts?)\b|\bpeanut[- ]free\b", lower):
        negated_allergens.add("Peanuts")
    if re.search(r"\b(?:no|without|free of)\s+(?:tree\s+nuts?|nuts?|cashews?|almonds?)\b|\bnut[- ]free\b", lower):
        negated_allergens.add("Tree Nuts")
    if re.search(r"\b(?:no|without|free of)\s+(?:dairy|milk|ghee|paneer|curd)\b|\bdairy[- ]free\b", lower):
        negated_allergens.add("Dairy / Milk")
    if re.search(r"\b(?:no|without|free of)\s+(?:gluten|wheat)\b|\bgluten[- ]free\b", lower):
        negated_allergens.add("Gluten / Wheat")

    for allergen_name, keywords in ALLERGEN_KEYWORD_RULES:
        if allergen_name in negated_allergens:
            continue
        matched = False
        for kw in keywords:
            if any(ord(ch) > 127 for ch in kw):
                if kw in combined:
                    matched = True
                    break
            elif re.search(rf"\b{re.escape(kw.strip())}\b", lower):
                matched = True
                break
        if matched and allergen_name not in detected:
            detected.append(allergen_name)

    note_bits: list[str] = []
    if re.search(r"\b(?:may contain|traces of|shared\s+(?:\w+\s+)?(?:kitchen|oil|vessel|utensil)|cross[- ]contact)\b", lower):
        m = re.search(r"((?:may contain|traces of|prepared in|shared\s+(?:\w+\s+)?(?:kitchen|oil|vessel|utensil))[^.,;\n]*)", combined, flags=re.IGNORECASE)
        if m:
            note_bits.append(m.group(1).strip().capitalize())

    return detected, "; ".join(note_bits)[:240]


def _normalize_payload(
    raw: dict[str, Any],
    source: str,
    message: str,
    detected_language: str = "English",
    context_text: str = "",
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

    inferred_list, inferred_note = infer_allergens_from_food(food_name, context_text)
    raw_allergens = raw.get("allergens")
    raw_notes = str(raw.get("allergen_notes") or "").strip()
    if raw_allergens:
        allergen_csv, clean_note = normalize_allergens(raw_allergens, raw_notes or inferred_note)
    else:
        allergen_csv, clean_note = normalize_allergens(inferred_list, raw_notes or inferred_note)
    allergen_list = [a.strip() for a in allergen_csv.split(",") if a.strip() and a.strip() in FSSAI_ALLERGENS]

    return {
        "ok": bool(food_name),
        "food_name": food_name,
        "is_veg": is_veg,
        "quantity": quantity,
        "safe_hours": safe_hours,
        "perishability_type": perish,
        "allergens": allergen_list,
        "allergen_notes": clean_note,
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

    inferred_allergens, inferred_notes = infer_allergens_from_food(food_name, cleaned)
    return {
        "food_name": food_name,
        "is_veg": is_veg,
        "quantity": quantity,
        "safe_hours": safe_hours,
        "perishability_type": perish,
        "allergens": inferred_allergens,
        "allergen_notes": inferred_notes,
    }


def parse_surplus_intake(
    text: str,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Parse donor text/photo (EN/KN/HI) via cascade: OpenRouter -> instant local parser -> manual editable form."""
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
            "allergens": [],
            "allergen_notes": "",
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
                context_text=cleaned_text,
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
            "allergens": [],
            "allergen_notes": "",
            "detected_language": detected_lang,
            "provider": "local",
            "fallback_reason": "offline_mode",
            "source": "manual_fallback",
            "message": "Offline Mode is active (photo-only parsing requires OpenRouter vision). Type a brief dish description or complete the form below.",
        }

    fallback_reason = ""
    fallback_hint = ""
    openrouter_key = get_openrouter_api_key()
    openrouter_models = get_openrouter_models()

    # Tier 1: OpenRouter OpenAI-compatible chat completions (8-second timeout per model, automatic model failover)
    if openrouter_key and openrouter_models:
        try:
            prompt_text = (
                "Extract surplus food details from this Mysuru donor note "
                "(English, Kannada, Kanglish, Hindi, or Hinglish) and return ONLY valid JSON:\n"
                f"{cleaned_text or 'See attached food photo.'}"
            )
            user_content = _build_openrouter_user_content(
                prompt_text=prompt_text,
                image_bytes=image_bytes,
                image_mime=image_mime,
            )
            ai_data, used_model = _openrouter_chat_with_failover(
                api_key=openrouter_key,
                model_names=openrouter_models,
                system_prompt=SYSTEM_PROMPT,
                user_content=user_content,
                timeout=TIMEOUT_SECONDS,
                had_image=bool(image_bytes),
            )
            switched_note = (
                f" · switched from {openrouter_models[0]}"
                if len(openrouter_models) > 1 and used_model != openrouter_models[0]
                else ""
            )
            out = _normalize_payload(
                ai_data,
                source="openrouter",
                detected_language=detected_lang,
                context_text=cleaned_text,
                message=f"Auto-filled via OpenRouter ({used_model}{switched_note} · {detected_lang} intake). Review details and confirm safety below.",
            )
            out["model_used"] = used_model
            out["provider"] = "openrouter"
            out["fallback_reason"] = ""
            return out
        except Exception as exc:
            fallback_reason, fallback_hint = _classify_openrouter_error(exc, had_image=bool(image_bytes))
    elif not openrouter_key:
        fallback_reason = "no_api_key"
    else:
        fallback_reason = "no_model"

    # Tier 2: Existing Built-In Local Multilingual Keyword Parser
    local = _local_keyword_parse(cleaned_text)
    if local:
        hint_suffix = f" ({fallback_hint})" if fallback_hint else ""
        if fallback_reason == "no_api_key":
            prefix_msg = "OPENROUTER_API_KEY not configured — auto-filled via built-in"
        elif fallback_reason == "no_model":
            prefix_msg = "OPENROUTER_MODEL not set in secrets/env — auto-filled via built-in"
        elif fallback_reason == "timeout":
            prefix_msg = f"OpenRouter timed out (>{TIMEOUT_SECONDS}s) — auto-filled instantly via built-in"
        elif fallback_reason == "quota_exhausted":
            prefix_msg = f"OpenRouter quota/rate limit reached{hint_suffix} — auto-filled instantly via built-in"
        elif fallback_reason == "auth_error":
            prefix_msg = f"OpenRouter key error{hint_suffix} — auto-filled instantly via built-in"
        elif fallback_reason == "vision_unsupported":
            prefix_msg = f"Selected OpenRouter model does not support images{hint_suffix} — auto-filled from text via built-in"
        else:
            prefix_msg = f"OpenRouter unavailable{hint_suffix} — auto-filled instantly via built-in"
        out = _normalize_payload(
            local,
            source="local_fallback",
            detected_language=detected_lang,
            context_text=cleaned_text,
            message=f"{prefix_msg} {detected_lang} offline parser. Review details and confirm safety below.",
        )
        out["provider"] = "local"
        out["fallback_reason"] = fallback_reason
        return out

    # Tier 3: Manual Editable Form Fallback
    if fallback_reason == "vision_unsupported":
        manual_msg = (
            f"The configured OPENROUTER_MODEL ('{', '.join(openrouter_models)}') rejected the uploaded photo ({fallback_hint}). "
            "Add a brief dish note above or complete the editable form below."
        )
    elif fallback_reason in ("no_api_key", "no_model"):
        manual_msg = (
            "Photo-only intake needs OPENROUTER_API_KEY and OPENROUTER_MODEL configured. "
            "Add a short dish note above or complete the editable confirmation form below."
        )
    else:
        manual_msg = (
            f"OpenRouter could not parse the photo ({fallback_hint or fallback_reason}). "
            "Add a short dish note above or complete the editable confirmation form below."
        )
    return {
        "ok": False,
        "food_name": "",
        "is_veg": True,
        "quantity": 40,
        "safe_hours": 4.0,
        "perishability_type": "perishable",
        "allergens": [],
        "allergen_notes": "",
        "detected_language": detected_lang,
        "provider": "local",
        "fallback_reason": fallback_reason,
        "source": "manual_fallback",
        "message": manual_msg,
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

    # Strict check: without OpenRouter online, require at least one known food term or close typo similarity
    best_sim = max(
        (_token_similarity(cleaned, dish) for dish in (KNOWN_PERISHABLE_DISHES + KNOWN_NON_PERISHABLE_ITEMS)),
        default=0.0,
    )
    if best_sim >= 0.45:
        return False, f"'{cleaned}' looks like a misspelled or unclear dish name. Choose one of the suggested valid names below."
    return False, f"'{cleaned}' is not recognized as a valid food item. Please select one of the suggested names below or enter a clear dish name."


def validate_food_name_and_suggest(
    food_name: str,
    perishability_type: str = "perishable",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Validate whether a food name is genuine or gibberish, returning 3 clickable valid suggestions."""
    cleaned = (food_name or "").strip()
    local_ok, local_reason = _heuristic_check_food_name(cleaned, perishability_type=perishability_type)
    local_suggestions = _pick_local_suggestions(cleaned, perishability_type=perishability_type)

    def _merge_suggestions(ai_suggs: Any) -> list[str]:
        merged: list[str] = []
        if isinstance(ai_suggs, list):
            for s in ai_suggs:
                s_clean = str(s or "").strip()
                if len(s_clean) >= 3 and s_clean not in merged:
                    merged.append(s_clean)
        for fb in local_suggestions:
            if len(merged) >= 3:
                break
            if fb not in merged:
                merged.append(fb)
        return merged[:3]

    # Known food lexicon / Kannada / Hindi script passes locally with zero API quota used
    if local_ok:
        return {
            "is_valid": True,
            "reason": local_reason,
            "suggestions": local_suggestions[:3],
            "provider": "local",
            "source": "offline_mode" if offline_mode else "local_validator",
        }

    # Obvious keyboard mash / short strings / explicit offline mode skip network completely
    low_clean = cleaned.lower()
    if (
        offline_mode
        or len(cleaned) < 3
        or low_clean in OBVIOUS_GIBBERISH_TOKENS
        or any(mash in low_clean for mash in KEYBOARD_MASH_SUBSTRINGS)
        or re.fullmatch(r"[\d\W_]+", cleaned or "") is not None
    ):
        return {
            "is_valid": False,
            "reason": local_reason,
            "suggestions": local_suggestions[:3],
            "provider": "local",
            "source": "offline_mode" if offline_mode else "local_validator",
        }

    # OpenRouter for ambiguous unrecognized dish names or nuanced typos
    openrouter_key = get_openrouter_api_key()
    openrouter_models = get_openrouter_models()
    if openrouter_key and openrouter_models:
        try:
            res, used_model = _openrouter_chat_with_failover(
                api_key=openrouter_key,
                model_names=openrouter_models,
                system_prompt=(
                    "Validate whether an input is a genuine, clear food dish or packaged food item for Mysuru, India. "
                    'Return ONLY JSON: {"is_valid": boolean, "reason": string, "suggestions": [string, string, string]}. '
                    "Reject gibberish, keyboard mash, placeholders, or non-food items and always provide 3 valid Mysuru food suggestions."
                ),
                user_content=f"Category: {perishability_type}\nInput food name: '{cleaned}'",
                timeout=TIMEOUT_SECONDS,
            )
            return {
                "is_valid": bool(res.get("is_valid", False)),
                "reason": str(res.get("reason") or ("Valid food item." if res.get("is_valid") else local_reason)),
                "suggestions": _merge_suggestions(res.get("suggestions")),
                "provider": "openrouter",
                "model_used": used_model,
                "source": "openrouter",
            }
        except Exception as exc:
            _classify_openrouter_error(exc)

    # Local fuzzy validator fallback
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


def suggest_expiry_window(
    food_name: str,
    perishability_type: str = "perishable",
    storage_mode: str = "Hot Held (>60°C)",
    is_veg: bool = True,
    use_ai: bool = False,
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Recommend a safe expiry window (hours) with rationale for explicit human approval.

    Uses the deterministic FSSAI rule advisor by default; when use_ai=True (and not offline_mode),
    calls OpenRouter first and falls back to the FSSAI rule advisor.
    """
    fallback = _local_expiry_advice(food_name, perishability_type, storage_mode, is_veg)
    fallback["recommended_hours"] = fallback["suggested_hours"]
    fallback["provider"] = "local"
    fallback["fallback_reason"] = "offline_mode" if offline_mode else ""

    if not use_ai or offline_mode or not (food_name or "").strip():
        return fallback

    fallback_reason = ""
    openrouter_key = get_openrouter_api_key()
    openrouter_models = get_openrouter_models()
    if openrouter_key and openrouter_models:
        try:
            res, used_model = _openrouter_chat_with_failover(
                api_key=openrouter_key,
                model_names=openrouter_models,
                system_prompt=(
                    "Recommend a conservative FSSAI-aligned safe-to-eat/pickup window in hours for a Mysuru food donation. "
                    'Return ONLY JSON: {"suggested_hours": number, "rationale": string}. '
                    "Perishable cooked food: 1.5 to 6.0 hours. Non-perishable sealed dry goods: 24.0 to 72.0 hours."
                ),
                user_content=(
                    f"Dish/Item: {food_name.strip()}\n"
                    f"Category: {perishability_type}\n"
                    f"Diet: {'Vegetarian' if is_veg else 'Non-Vegetarian'}\n"
                    f"Storage Mode: {storage_mode}"
                ),
                timeout=TIMEOUT_SECONDS,
            )
            raw_h = float(res.get("suggested_hours", fallback["suggested_hours"]))
            clamped = round(max(fallback["min_hours"], min(fallback["max_hours"], raw_h)) * 2.0) / 2.0
            return {
                **fallback,
                "suggested_hours": clamped,
                "recommended_hours": clamped,
                "rationale": str(res.get("rationale") or fallback["rationale"]),
                "provider": "openrouter",
                "model_used": used_model,
                "fallback_reason": "",
                "source": "openrouter",
            }
        except Exception as exc:
            fallback_reason, _ = _classify_openrouter_error(exc)
    elif not openrouter_key:
        fallback_reason = "no_api_key"
    else:
        fallback_reason = "no_model"

    fallback["fallback_reason"] = fallback_reason
    return fallback


# =============================================================================
# 3. VOICE INTAKE (WEB SPEECH LIVE DICTATION + TEXT/OPENROUTER EXTRACTION)
# =============================================================================
def transcribe_voice_intake(
    audio_bytes: bytes | None,
    audio_mime: str = "audio/wav",
    fallback_text: str = "",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Process EN/KN/HI voice intake from Live Browser Dictation transcript or fallback text via OpenRouter -> local."""
    del audio_mime
    if not audio_bytes and not fallback_text.strip():
        return {
            "ok": False,
            "transcript": "",
            "food_name": "",
            "is_veg": True,
            "quantity": 40,
            "safe_hours": 4.0,
            "perishability_type": "perishable",
            "allergens": [],
            "allergen_notes": "",
            "detected_language": "None",
            "model_used": None,
            "provider": "local",
            "fallback_reason": "",
            "parsed": None,
            "source": "no_audio",
            "message": "Use the free Live Browser Dictation button above (English / Kannada / Hindi) or enter a short note.",
        }

    transcript = fallback_text.strip()
    if transcript:
        parsed = parse_surplus_intake(text=transcript, offline_mode=offline_mode)
        msg = (
            f"Offline / Local Mode — parsed \"{transcript}\" ({parsed.get('detected_language', 'Local')}) instantly."
            if offline_mode and parsed.get("ok")
            else (
                f"Transcribed ({parsed.get('detected_language', 'English/Kannada/Hindi')}): \"{transcript}\" — form auto-filled."
                if parsed.get("ok")
                else f"Transcribed text: \"{transcript}\" — review and complete the fields below."
            )
        )
        return {
            **parsed,
            "transcript": transcript,
            "parsed": parsed,
            "model_used": parsed.get("model_used"),
            "provider": parsed.get("provider", "local"),
            "fallback_reason": parsed.get("fallback_reason", ""),
            "source": "offline_mode" if offline_mode else "fallback_text",
            "message": msg,
        }

    return {
        "ok": False,
        "transcript": "",
        "food_name": "",
        "is_veg": True,
        "quantity": 40,
        "safe_hours": 4.0,
        "perishability_type": "perishable",
        "allergens": [],
        "allergen_notes": "",
        "detected_language": "Voice",
        "model_used": None,
        "provider": "local",
        "fallback_reason": "audio_upload_uses_web_speech",
        "parsed": None,
        "source": "web_speech_recommended",
        "message": (
            "Raw audio clip transcription requires browser speech recognition. "
            "Use the Live Browser Dictation button above (English / Kannada / Hindi via Web Speech API) "
            "or type a brief food description."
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


def estimate_portions_from_input(
    text: str = "",
    container_hint: str = "",
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    perishability_type: str = "perishable",
    offline_mode: bool = False,
) -> dict[str, Any]:
    """Estimate meal portion count & confidence range via OpenRouter Vision -> local vessel heuristic."""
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
    openrouter_key = get_openrouter_api_key()
    openrouter_models = get_openrouter_models()
    if openrouter_key and openrouter_models and (image_bytes or text.strip() or container_hint.strip()):
        try:
            prompt_text = (
                "Estimate realistic adult Indian meal portions (1 cooked meal ~ 400g) "
                "from the food photo and/or container description. "
                'Return ONLY JSON: {"estimated_portions": int, "min_portions": int, "max_portions": int, '
                '"confidence": "High"|"Medium"|"Estimated", "vessel_summary": string, "reasoning": string}.\n'
                f"Category: {perishability_type}\n"
                f"Description: {text.strip() or 'Not provided'}\n"
                f"Container/Vessel Hint: {container_hint.strip() or 'Not provided'}"
            )
            user_content = _build_openrouter_user_content(
                prompt_text=prompt_text,
                image_bytes=image_bytes,
                image_mime=image_mime,
            )
            res, used_model = _openrouter_chat_with_failover(
                api_key=openrouter_key,
                model_names=openrouter_models,
                system_prompt="Estimate food portions accurately for Mysuru food redistribution and output strict JSON only.",
                user_content=user_content,
                timeout=TIMEOUT_SECONDS,
                had_image=bool(image_bytes),
            )
            return _normalize_est(
                res,
                source="openrouter_vision" if image_bytes else "openrouter",
                provider="openrouter",
                model_used=used_model,
            )
        except Exception as exc:
            fallback_reason, _ = _classify_openrouter_error(exc, had_image=bool(image_bytes))
    elif not openrouter_key:
        fallback_reason = "no_api_key"
    elif not openrouter_models:
        fallback_reason = "no_model"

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
      ? "Applied to Surplus Description! Click Auto-Fill Details below."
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


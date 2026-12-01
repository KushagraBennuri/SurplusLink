/**
 * Server-side Google Gemini food intake parser (@google/genai) with 8s timeout
 * and offline smart keyword fallback, migrated from intake_ai.py.
 */

import { GoogleGenAI, Type } from '@google/genai';
import type { IntakeParseResult } from './types.ts';

const TIMEOUT_MS = 8000;
const GEMINI_MODEL = 'gemini-4-hydrogen';

const SYSTEM_PROMPT =
  'You extract surplus cooked food donation details for Mysuru hotels, canteens, and caterers. ' +
  'Return ONLY valid JSON matching these exact keys: ' +
  '{"food_name": string, "is_veg": boolean, "quantity": integer, "safe_hours": number}. ' +
  'Estimate realistic meal portions if given boxes/trays/kg (e.g., 1 box = 1 meal, 1 tray ~ 20 meals, 1 kg ~ 4 meals) ' +
  'and realistic safe_hours for cooked Indian food (typically 2 to 5 hours). ' +
  'Never certify food safety—the human donor always reviews and confirms.';

const NON_VEG_KEYWORDS = [
  'chicken',
  'mutton',
  'fish',
  'egg',
  'prawn',
  'non-veg',
  'non veg',
  'meat',
];

function normalizePayload(
  raw: Record<string, unknown>,
  source: IntakeParseResult['source'],
  message: string,
): IntakeParseResult {
  const foodName = String(raw.food_name ?? raw.food_item ?? '').trim();
  const isVegRaw = raw.is_veg ?? true;
  let isVeg: boolean;
  if (typeof isVegRaw === 'string') {
    isVeg = ['true', '1', 'yes', 'veg', 'vegetarian'].includes(isVegRaw.trim().toLowerCase());
  } else {
    isVeg = Boolean(isVegRaw);
  }

  const parsedQty = Number(raw.quantity);
  const quantity = Number.isFinite(parsedQty) ? Math.max(1, Math.min(500, Math.trunc(parsedQty))) : 40;

  const parsedHours = Number(raw.safe_hours);
  const safeHours = Number.isFinite(parsedHours)
    ? Math.max(0.5, Math.min(12.0, parsedHours))
    : 4.0;

  return {
    ok: Boolean(foodName),
    food_name: foodName,
    is_veg: isVeg,
    quantity,
    safe_hours: safeHours,
    source,
    message,
  };
}

function localKeywordParse(text: string): Record<string, unknown> | null {
  const cleaned = (text || '').trim();
  if (!cleaned) return null;

  const lower = cleaned.toLowerCase();
  const isVeg = !NON_VEG_KEYWORDS.some((kw) => lower.includes(kw));

  let hoursMatch = lower.match(/safe(?:\s+for)?\s+(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b/);
  if (!hoursMatch) {
    hoursMatch = lower.match(/\b(\d+(?:\.\d+)?)\s*(?:hr|hrs|hour|hours)\b/);
  }
  const safeHours = hoursMatch
    ? Math.max(0.5, Math.min(12.0, Number.parseFloat(hoursMatch[1])))
    : 4.0;

  const qtyMatch = lower.match(
    /\b(\d+)\s*(?:boxes|box|plates|plate|portions|portion|servings|serving|meals|meal|packs|pack|kg|trays|tray)?\b/,
  );
  const rawNum = qtyMatch ? Number.parseInt(qtyMatch[1], 10) : 40;
  let quantity: number;
  if (qtyMatch && lower.includes('tray')) {
    quantity = rawNum * 20;
  } else if (qtyMatch && lower.includes('kg')) {
    quantity = rawNum * 4;
  } else {
    quantity = rawNum;
  }
  quantity = Math.max(1, Math.min(500, quantity));

  const dishMatch = cleaned.match(
    /(?:plates|boxes|portions|servings|meals|packs|trays|kg)\s+of\s+([a-zA-Z&\s]+?)(?:,|ready|left|from|safe|cooked|\bat\b|$)/i,
  );
  let foodName: string;
  if (dishMatch) {
    foodName = dishMatch[1].replace(/^[ .,-]+|[ .,-]+$/g, '');
  } else {
    let stripped = cleaned.replace(/^(?:we have|about|around)?\s*\d+\s*/i, '');
    stripped = stripped.split(/,|safe\s+for|cooked\s+|ready\s+now|\s+at\s+|\s+from\s+/i)[0];
    foodName = stripped.replace(/^[ .,-]+|[ .,-]+$/g, '');
  }

  if (!foodName) {
    foodName = 'Cooked Surplus Meal';
  } else {
    foodName = foodName
      .split(/\s+/)
      .map((w) =>
        ['and', '&', 'of'].includes(w.toLowerCase())
          ? w
          : w.charAt(0).toUpperCase() + w.slice(1).toLowerCase(),
      )
      .join(' ');
  }

  return {
    food_name: foodName,
    is_veg: isVeg,
    quantity,
    safe_hours: safeHours,
  };
}

async function callGeminiDirect(
  apiKey: string,
  text: string,
  imageBase64?: string,
  imageMime = 'image/jpeg',
): Promise<Record<string, unknown>> {
  const ai = new GoogleGenAI({
    apiKey,
    httpOptions: {
      headers: {
        'User-Agent': 'aistudio-build',
      },
    },
  });

  const parts: Array<{ text: string } | { inlineData: { mimeType: string; data: string } }> = [
    {
      text: `Extract surplus food details from this donor note:\n${text || 'See attached food photo.'}`,
    },
  ];

  if (imageBase64) {
    parts.push({
      inlineData: {
        mimeType: imageMime || 'image/jpeg',
        data: imageBase64,
      },
    });
  }

  const callPromise = ai.models.generateContent({
    model: GEMINI_MODEL,
    contents: { parts },
    config: {
      systemInstruction: SYSTEM_PROMPT,
      responseMimeType: 'application/json',
      responseSchema: {
        type: Type.OBJECT,
        properties: {
          food_name: { type: Type.STRING },
          is_veg: { type: Type.BOOLEAN },
          quantity: { type: Type.INTEGER },
          safe_hours: { type: Type.NUMBER },
        },
        required: ['food_name', 'is_veg', 'quantity', 'safe_hours'],
      },
    },
  });

  const timeoutPromise = new Promise<never>((_, reject) => {
    setTimeout(() => reject(new Error('GEMINI_TIMEOUT')), TIMEOUT_MS);
  });

  const response = await Promise.race([callPromise, timeoutPromise]);
  const parsed = JSON.parse((response.text ?? '{}').trim());
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('Gemini returned non-object JSON.');
  }
  return parsed as Record<string, unknown>;
}

export async function parseSurplusIntake(params: {
  text?: string;
  imageBase64?: string;
  imageMime?: string;
}): Promise<IntakeParseResult> {
  const cleanedText = (params.text ?? '').trim();
  const hasImage = Boolean(params.imageBase64);

  if (!cleanedText && !hasImage) {
    return {
      ok: false,
      food_name: '',
      is_veg: true,
      quantity: 40,
      safe_hours: 4.0,
      source: 'manual_fallback',
      message: 'Enter a food description or upload a photo, or fill the form below manually.',
    };
  }

  const geminiKey = (process.env.GEMINI_API_KEY ?? '').trim();
  if (geminiKey && !geminiKey.includes('MY_GEMINI')) {
    try {
      const geminiData = await callGeminiDirect(
        geminiKey,
        cleanedText,
        params.imageBase64,
        params.imageMime,
      );
      return normalizePayload(
        geminiData,
        'gemini_direct',
        'Auto-filled via Google Gemini. Review details and confirm safety below.',
      );
    } catch (err) {
      const isTimeout = err instanceof Error && err.message === 'GEMINI_TIMEOUT';
      const local = localKeywordParse(cleanedText);
      if (isTimeout) {
        if (local) {
          return normalizePayload(
            local,
            'local_fallback',
            'Gemini timed out (>8s) — auto-filled via offline smart fallback. Review and confirm safety below.',
          );
        }
        return {
          ok: false,
          food_name: '',
          is_veg: true,
          quantity: 40,
          safe_hours: 4.0,
          source: 'manual_fallback',
          message: 'Gemini timed out (>8s). Automatic manual backup form active below.',
        };
      }
      const errDetail = err instanceof Error ? err.message : 'Gemini request failed';
      if (local) {
        return normalizePayload(
          local,
          'local_fallback',
          `Gemini unavailable (${errDetail}) — auto-filled via offline smart fallback. Review and confirm safety below.`,
        );
      }
      return {
        ok: false,
        food_name: '',
        is_veg: true,
        quantity: 40,
        safe_hours: 4.0,
        source: 'manual_fallback',
        message: `Gemini error: ${errDetail}. Please complete the manual backup form below.`,
      };
    }
  }

  const local = localKeywordParse(cleanedText);
  if (local) {
    return normalizePayload(
      local,
      'local_fallback',
      'Gemini key not active — auto-filled via offline smart fallback. Review and confirm safety below.',
    );
  }

  return {
    ok: false,
    food_name: '',
    is_veg: true,
    quantity: 40,
    safe_hours: 4.0,
    source: 'manual_fallback',
    message: 'Photo-only upload without Gemini key. Please complete the manual backup form below.',
  };
}

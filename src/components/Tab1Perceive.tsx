import React, { useState } from 'react';
import { Loader2, Upload, X } from 'lucide-react';
import type { AppState, IntakeParseResult } from '../types';
import { RichText } from './RichText';

interface Tab1PerceiveProps {
  donors: Array<[string, string]>;
  onStateUpdated: (nextState: AppState) => void;
}

interface BannerState {
  kind: 'success' | 'error' | 'info' | 'warning';
  text: string;
}

const BANNER_STYLES: Record<BannerState['kind'], string> = {
  success: 'bg-emerald-50 border-emerald-200 text-emerald-900',
  error: 'bg-red-50 border-red-200 text-red-900',
  info: 'bg-blue-50 border-blue-200 text-blue-900',
  warning: 'bg-amber-50 border-amber-200 text-amber-900',
};

export const Tab1Perceive: React.FC<Tab1PerceiveProps> = ({ donors, onStateUpdated }) => {
  const [quickBanner, setQuickBanner] = useState<BannerState | null>(null);
  const [expiredBanner, setExpiredBanner] = useState<string | null>(null);
  const [intakeSentence, setIntakeSentence] = useState('');
  const [photoFileName, setPhotoFileName] = useState<string | null>(null);
  const [photoBase64, setPhotoBase64] = useState<string | null>(null);
  const [photoMime, setPhotoMime] = useState<string>('image/jpeg');
  const [aiLoading, setAiLoading] = useState(false);
  const [aiStatus, setAiStatus] = useState<BannerState | null>(null);

  const [donorChoice, setDonorChoice] = useState(donors[0]?.[0] ?? 'Hotel Pai Vista');
  const [donorLocation, setDonorLocation] = useState(donors[0]?.[1] ?? 'Bannimantap, Mysuru');
  const [foodItem, setFoodItem] = useState('Vegetable Pulao & Kurma');
  const [quantity, setQuantity] = useState(50);
  const [isVeg, setIsVeg] = useState(true);
  const [hoursSinceCooked, setHoursSinceCooked] = useState(0.0);
  const [safeHours, setSafeHours] = useState(4.0);
  const [submitting, setSubmitting] = useState(false);
  const [formBanner, setFormBanner] = useState<BannerState | null>(null);

  const postAndMatchNow = async (payload: {
    donor_name: string;
    location: string;
    food_item: string;
    quantity: number;
    is_veg: boolean;
    safe_hours: number;
  }) => {
    setQuickBanner(null);
    const res = await fetch('/api/listings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (data.state) onStateUpdated(data.state);
    if (!data.accepted) {
      setQuickBanner({ kind: 'error', text: data.reason || 'Listing refused by safety check.' });
    } else if (data.warning) {
      setQuickBanner({ kind: 'warning', text: data.message });
    } else {
      setQuickBanner({ kind: 'success', text: data.message });
    }
  };

  const handleTestExpired = async () => {
    setExpiredBanner(null);
    const res = await fetch('/api/listings/test-expired', { method: 'POST' });
    const data = await res.json();
    if (data.state) onStateUpdated(data.state);
    setExpiredBanner(data.reason || 'Refused: expired batch.');
  };

  const handlePhotoUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) {
      setPhotoFileName(null);
      setPhotoBase64(null);
      return;
    }
    setPhotoFileName(file.name);
    setPhotoMime(file.type || 'image/jpeg');
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || '');
      const commaIdx = result.indexOf(',');
      setPhotoBase64(commaIdx >= 0 ? result.slice(commaIdx + 1) : result);
    };
    reader.readAsDataURL(file);
  };

  const handleAutoFillAi = async () => {
    setAiLoading(true);
    setAiStatus(null);
    try {
      const res = await fetch('/api/intake/parse', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: intakeSentence,
          imageBase64: photoBase64 ?? undefined,
          imageMime: photoMime,
        }),
      });
      const parsed: IntakeParseResult = await res.json();
      if (parsed.ok) {
        setFoodItem(parsed.food_name);
        setIsVeg(parsed.is_veg);
        setQuantity(parsed.quantity);
        setSafeHours(parsed.safe_hours);
        setAiStatus({
          kind: parsed.source === 'gemini_direct' ? 'success' : 'info',
          text: parsed.message,
        });
      } else {
        setAiStatus({ kind: 'warning', text: parsed.message });
      }
    } catch {
      setAiStatus({
        kind: 'warning',
        text: 'Unable to reach intake parser. Please complete the manual form below.',
      });
    } finally {
      setAiLoading(false);
    }
  };

  const handleDonorChange = (name: string) => {
    setDonorChoice(name);
    const match = donors.find(([dName]) => dName === name);
    if (match) {
      setDonorLocation(match[1]);
    }
  };

  const handleFormSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setFormBanner(null);
    try {
      const res = await fetch('/api/listings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          donor_name: donorChoice,
          location: donorLocation,
          food_item: foodItem.trim() || 'Cooked Surplus Meal',
          quantity: Number(quantity),
          is_veg: isVeg,
          hours_since_cooked: Number(hoursSinceCooked),
          safe_hours: Number(safeHours),
        }),
      });
      const data = await res.json();
      if (data.state) onStateUpdated(data.state);
      if (!data.accepted) {
        setFormBanner({ kind: 'error', text: data.reason || 'Refused by safety gate.' });
      } else if (data.warning) {
        setFormBanner({ kind: 'warning', text: data.message });
      } else {
        setFormBanner({ kind: 'success', text: data.message });
      }
    } finally {
      setSubmitting(false);
    }
  };

  const donorOptions = [...donors.map(([name]) => name), 'Other Mysuru Kitchen'];

  return (
    <div className="space-y-6">
      {/* One-Tap Repeat Donation */}
      <section className="space-y-3">
        <h3 className="text-lg font-semibold text-[#0F172A]">
          One-Tap Repeat Donation (For Busy Kitchens)
        </h3>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <button
            type="button"
            onClick={() =>
              postAndMatchNow({
                donor_name: 'Hotel Pai Vista',
                location: 'Bannimantap, Mysuru',
                food_item: 'Vegetable Pulao & Kurma',
                quantity: 60,
                is_veg: true,
                safe_hours: 4.0,
              })
            }
            className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-[#0F172A] hover:bg-[#F4F6F9] hover:border-[#0D3B66] transition-colors cursor-pointer"
          >
            ⚡ Hotel Pai Vista: 60 Veg Pulao
          </button>
          <button
            type="button"
            onClick={() =>
              postAndMatchNow({
                donor_name: 'Lalitha Mahal Palace Kitchen',
                location: 'Siddhartha Nagar, Mysuru',
                food_item: 'Bisi Bele Bath',
                quantity: 55,
                is_veg: true,
                safe_hours: 4.0,
              })
            }
            className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-[#0F172A] hover:bg-[#F4F6F9] hover:border-[#0D3B66] transition-colors cursor-pointer"
          >
            ⚡ Lalitha Mahal: 55 Bisi Bele Bath
          </button>
          <button
            type="button"
            onClick={() =>
              postAndMatchNow({
                donor_name: 'Ruchi Veg Darshini',
                location: 'Saraswathipuram, Mysuru',
                food_item: 'Masala Dosa & Sambar',
                quantity: 45,
                is_veg: true,
                safe_hours: 3.5,
              })
            }
            className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-[#0F172A] hover:bg-[#F4F6F9] hover:border-[#0D3B66] transition-colors cursor-pointer"
          >
            ⚡ Ruchi Darshini: 45 Masala Dosa
          </button>
        </div>

        {quickBanner && (
          <div className={`rounded-lg border px-4 py-3 text-sm ${BANNER_STYLES[quickBanner.kind]}`}>
            <RichText text={quickBanner.text} />
          </div>
        )}
      </section>

      <hr className="border-slate-200" />

      {/* 1. Perceive — Photo or Sentence Intake */}
      <section className="space-y-4">
        <div>
          <h3 className="text-lg font-semibold text-[#0F172A]">
            1. Perceive — Photo or Sentence Intake
          </h3>
          <p className="text-sm text-slate-600 mt-1">
            Upload a food photo or type one sentence. Google Gemini parses the details (with
            automatic offline smart fallback).
          </p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <button
            type="button"
            onClick={() => {
              setIntakeSentence('30 boxes of veg biryani ready now');
              setExpiredBanner(null);
            }}
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-[#0F172A] hover:bg-[#F4F6F9] transition-colors cursor-pointer"
          >
            Sample: 30 Boxes Veg Biryani
          </button>
          <button
            type="button"
            onClick={() => {
              setIntakeSentence(
                '80 portions of chicken biryani from Mysuru Palace Event Caterers, safe for 3.5 hours.',
              );
              setExpiredBanner(null);
            }}
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-[#0F172A] hover:bg-[#F4F6F9] transition-colors cursor-pointer"
          >
            Sample: Palace Non-Veg Biryani
          </button>
          <button
            type="button"
            onClick={handleTestExpired}
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-[#0F172A] hover:bg-red-50 hover:border-red-300 transition-colors cursor-pointer"
          >
            Test Safety Gate: Expired Batch
          </button>
        </div>

        {expiredBanner && (
          <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-900">
            {expiredBanner}
          </div>
        )}

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div className="md:col-span-2">
            <label className="block text-sm font-medium text-[#0F172A] mb-1.5">
              Describe the surplus food in plain English
            </label>
            <textarea
              value={intakeSentence}
              onChange={(e) => setIntakeSentence(e.target.value)}
              placeholder="e.g., 30 boxes of veg biryani ready now"
              rows={3}
              className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
            />
          </div>

          <div>
            <label className="block text-sm font-medium text-[#0F172A] mb-1.5">
              Optional food photo
            </label>
            <div className="rounded-lg border border-dashed border-slate-300 bg-[#F4F6F9] p-3 flex flex-col items-center justify-center min-h-[86px] text-center">
              {photoFileName ? (
                <div className="flex items-center gap-2 text-xs text-[#0F172A]">
                  <span className="truncate max-w-[160px] font-medium">{photoFileName}</span>
                  <button
                    type="button"
                    onClick={() => {
                      setPhotoFileName(null);
                      setPhotoBase64(null);
                    }}
                    className="p-1 rounded hover:bg-slate-200 text-slate-600 cursor-pointer"
                    aria-label="Remove uploaded photo"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              ) : (
                <label className="flex flex-col items-center gap-1 cursor-pointer text-xs text-slate-600 hover:text-[#0D3B66]">
                  <Upload className="w-4 h-4" />
                  <span>Browse JPG, PNG, WEBP</span>
                  <input
                    type="file"
                    accept="image/jpeg,image/png,image/webp"
                    onChange={handlePhotoUpload}
                    className="hidden"
                  />
                </label>
              )}
            </div>
          </div>
        </div>

        <div>
          <button
            type="button"
            disabled={aiLoading}
            onClick={handleAutoFillAi}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-[#0F172A] hover:bg-[#F4F6F9] disabled:opacity-60 transition-colors cursor-pointer"
          >
            {aiLoading && <Loader2 className="w-4 h-4 animate-spin text-[#0D3B66]" />}
            <span>{aiLoading ? 'Reading input with Google Gemini (8s timeout)...' : '✨ Auto-fill with AI'}</span>
          </button>
        </div>

        {aiStatus && (
          <div className={`rounded-lg border px-4 py-3 text-sm ${BANNER_STYLES[aiStatus.kind]}`}>
            {aiStatus.text}
          </div>
        )}

        {/* Confirm Surplus Form */}
        <form
          onSubmit={handleFormSubmit}
          className="rounded-xl border border-slate-200 bg-white p-5 space-y-4 shadow-xs"
        >
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-[#0F172A] mb-1">Donor Kitchen</label>
              <select
                value={donorChoice}
                onChange={(e) => handleDonorChange(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
              >
                {donorOptions.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-[#0F172A] mb-1">Pickup Area</label>
              <input
                type="text"
                value={donorLocation}
                onChange={(e) => setDonorLocation(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
            <div className="md:col-span-2">
              <label className="block text-sm font-medium text-[#0F172A] mb-1">Food Item</label>
              <input
                type="text"
                value={foodItem}
                onChange={(e) => setFoodItem(e.target.value)}
                className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-[#0F172A] mb-1">
                Meals / Portions
              </label>
              <input
                type="number"
                min={1}
                max={500}
                value={quantity}
                onChange={(e) => setQuantity(Math.max(1, Math.min(500, Number(e.target.value) || 1)))}
                className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-[#0F172A] mb-1">Food Type</label>
              <div className="flex items-center gap-4 pt-2">
                <label className="inline-flex items-center gap-1.5 text-sm text-[#0F172A] cursor-pointer">
                  <input
                    type="radio"
                    name="dietType"
                    checked={isVeg}
                    onChange={() => setIsVeg(true)}
                    className="accent-[#0D3B66]"
                  />
                  <span>Veg</span>
                </label>
                <label className="inline-flex items-center gap-1.5 text-sm text-[#0F172A] cursor-pointer">
                  <input
                    type="radio"
                    name="dietType"
                    checked={!isVeg}
                    onChange={() => setIsVeg(false)}
                    className="accent-[#0D3B66]"
                  />
                  <span>Non-Veg</span>
                </label>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-[#0F172A] mb-1">
                Hours Since Cooked (0 = just cooked)
              </label>
              <input
                type="number"
                min={0}
                max={12}
                step={0.5}
                value={hoursSinceCooked}
                onChange={(e) => setHoursSinceCooked(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-[#0F172A] mb-1">
                Total Safe Window (hours from cooked time)
              </label>
              <input
                type="number"
                min={0.5}
                max={12}
                step={0.5}
                value={safeHours}
                onChange={(e) => setSafeHours(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
              />
            </div>
          </div>

          <p className="text-xs text-slate-500">
            Human-in-the-loop safety rule: Donor reviews and clicks Confirm (AI never certifies food
            safety on its own).
          </p>

          <button
            type="submit"
            disabled={submitting}
            className="rounded-lg bg-[#0D3B66] px-5 py-2.5 text-sm font-semibold text-white hover:bg-[#092b4c] disabled:opacity-60 transition-colors cursor-pointer"
          >
            {submitting ? 'Posting...' : 'Confirm & Post Surplus'}
          </button>

          {formBanner && (
            <div className={`rounded-lg border px-4 py-3 text-sm ${BANNER_STYLES[formBanner.kind]}`}>
              <RichText text={formBanner.text} />
            </div>
          )}
        </form>
      </section>
    </div>
  );
};

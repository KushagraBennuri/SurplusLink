import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { ActiveListing, AppState, RankingResponse, VolunteerProfile } from '../types';
import { RichText } from './RichText';

interface Tab2DecideProps {
  activeListings: ActiveListing[];
  volunteers: VolunteerProfile[];
  ngoStateVersion: string;
  onStateUpdated: (nextState: AppState) => void;
}

interface ActionBanner {
  kind: 'success' | 'warning' | 'error';
  text: string;
}

export const Tab2Decide: React.FC<Tab2DecideProps> = ({
  activeListings,
  volunteers,
  ngoStateVersion,
  onStateUpdated,
}) => {
  const [selectedId, setSelectedId] = useState<number | null>(activeListings[0]?.id ?? null);
  const [ranking, setRanking] = useState<RankingResponse | null>(null);
  const [actionBanner, setActionBanner] = useState<ActionBanner | null>(null);
  const [busy, setBusy] = useState(false);
  const [assignedVolunteers, setAssignedVolunteers] = useState<Record<number, string>>({});
  const [trailOpen, setTrailOpen] = useState(false);

  useEffect(() => {
    if (activeListings.length === 0) {
      setSelectedId(null);
    } else if (!activeListings.some((item) => item.id === selectedId)) {
      setSelectedId(activeListings[0].id);
    }
  }, [activeListings, selectedId]);

  const selectedListing = useMemo(
    () => activeListings.find((item) => item.id === selectedId) ?? null,
    [activeListings, selectedId],
  );

  useEffect(() => {
    const qty = selectedListing?.quantity ?? 50;
    const weekday = selectedListing?.weekday ?? '';
    const cookedDate = selectedListing ? new Date(selectedListing.cooked_at) : new Date();
    const hour = Number.isNaN(cookedDate.getTime()) ? new Date().getHours() : cookedDate.getHours();

    const params = new URLSearchParams({
      quantity: String(qty),
      hour: String(hour),
    });
    if (weekday) params.set('weekday', weekday);

    let cancelled = false;
    fetch(`/api/rankings?${params.toString()}`)
      .then((r) => r.json())
      .then((data: RankingResponse) => {
        if (!cancelled) setRanking(data);
      })
      .catch(() => {});

    return () => {
      cancelled = true;
    };
  }, [selectedListing?.id, selectedListing?.quantity, selectedListing?.weekday, selectedListing?.cooked_at, ngoStateVersion]);

  const handleQuickDemoBatch = async () => {
    setBusy(true);
    setActionBanner(null);
    try {
      const res = await fetch('/api/listings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          donor_name: 'Hotel Pai Vista',
          location: 'Bannimantap, Mysuru',
          food_item: 'Vegetable Pulao & Kurma',
          quantity: 50,
          is_veg: true,
          safe_hours: 4.0,
        }),
      });
      const data = await res.json();
      if (data.state) onStateUpdated(data.state);
      if (data.listing_id) setSelectedId(data.listing_id);
      if (data.message) setActionBanner({ kind: 'success', text: data.message });
    } finally {
      setBusy(false);
    }
  };

  const pendingOffer = selectedListing?.offers.find((o) => o.status === 'pending') ?? null;
  const acceptedOffer = selectedListing?.offers.find((o) => o.status === 'accepted') ?? null;

  const handleRespond = async (outcome: 'accepted' | 'declined') => {
    if (!pendingOffer) return;
    setBusy(true);
    setActionBanner(null);
    try {
      const res = await fetch(`/api/offers/${pendingOffer.id}/respond`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          outcome,
          reply_minutes: outcome === 'accepted' ? 4.5 : 3.5,
          ngo_name: pendingOffer.ngo_name,
        }),
      });
      const data = await res.json();
      if (data.state) onStateUpdated(data.state);
      setActionBanner({
        kind: data.kind === 'warning' ? 'warning' : 'success',
        text: data.message || 'Offer updated.',
      });
    } finally {
      setBusy(false);
    }
  };

  const handleEscalate = async () => {
    if (!selectedListing || !pendingOffer) return;
    setBusy(true);
    setActionBanner(null);
    try {
      const res = await fetch(`/api/listings/${selectedListing.id}/escalate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ngo_name: pendingOffer.ngo_name }),
      });
      const data = await res.json();
      if (data.state) onStateUpdated(data.state);
      setActionBanner({
        kind: data.escalated ? 'warning' : 'error',
        text: data.message || 'Escalation ended.',
      });
    } finally {
      setBusy(false);
    }
  };

  const volunteerOptions = [
    'NGO Own Vehicle',
    ...volunteers.map((v) => `${v.name} — ${v.vehicle} (${v.area})`),
  ];

  const needsVolunteer = Boolean(acceptedOffer && !acceptedOffer.has_vehicle);
  const chosenDriver = selectedListing
    ? assignedVolunteers[selectedListing.id] ?? volunteerOptions[needsVolunteer ? 1 : 0]
    : volunteerOptions[0];

  const handleConfirmDelivery = async () => {
    if (!selectedListing) return;
    setBusy(true);
    setActionBanner(null);
    try {
      const res = await fetch(`/api/listings/${selectedListing.id}/deliver`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ driver: chosenDriver }),
      });
      const data = await res.json();
      if (data.state) onStateUpdated(data.state);
      setActionBanner({
        kind: 'success',
        text: data.message || 'Delivery confirmed!',
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <h3 className="text-lg font-semibold text-[#0F172A]">
        2. Predict, Decide, Act &amp; Learn — Smart NGO Matching
      </h3>

      {activeListings.length === 0 ? (
        <div className="space-y-3">
          <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
            No active open or claimed listings right now. Post one in Tab 1 or launch a quick demo
            batch below.
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={handleQuickDemoBatch}
            className="rounded-lg bg-[#0D3B66] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#092b4c] disabled:opacity-60 transition-colors cursor-pointer"
          >
            Create Quick Mysuru Demo Batch (50 meals)
          </button>
          <hr className="border-slate-200" />
        </div>
      ) : (
        <div className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-[#0F172A] mb-1.5">
              Active Listing
            </label>
            <select
              value={selectedId ?? ''}
              onChange={(e) => {
                setSelectedId(Number(e.target.value));
                setActionBanner(null);
              }}
              className="w-full rounded-lg border border-slate-300 bg-[#F4F6F9] px-3 py-2.5 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:bg-white focus:outline-none"
            >
              {activeListings.map((item) => (
                <option key={item.id} value={item.id}>
                  #{item.id} — {item.food_item} ({item.quantity} meals, {item.donor_name},{' '}
                  {item.status.toUpperCase()})
                </option>
              ))}
            </select>
          </div>

          {selectedListing && (
            <>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
                  <div className="text-xs font-medium text-slate-500">Quantity</div>
                  <div className="text-2xl font-bold text-[#0F172A] mt-1">
                    {selectedListing.quantity} meals
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
                  <div className="text-xs font-medium text-slate-500">Status</div>
                  <div className="text-2xl font-bold text-[#0F172A] mt-1">
                    {selectedListing.status.toUpperCase()}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
                  <div className="text-xs font-medium text-slate-500">Safe-Until Countdown</div>
                  <div className="text-2xl font-bold text-[#0F172A] mt-1">
                    {selectedListing.mins_left} min left
                  </div>
                </div>
              </div>

              {selectedListing.mins_left <= 60 && (
                <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                  Urgent safety alert: only {selectedListing.mins_left} minutes left before expiry!
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* ML Plain-English Explanation */}
      {ranking && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-950 leading-relaxed">
          <strong className="font-semibold">Why NGOs are ordered this way: </strong>
          <RichText text={ranking.why_summary} />
        </div>
      )}

      {/* Ranked NGOs Table */}
      {ranking && ranking.ranked_ngos.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-200">
          <table className="min-w-full divide-y divide-slate-200 text-sm">
            <thead className="bg-[#F4F6F9] text-left text-xs font-semibold text-slate-600 uppercase tracking-wider">
              <tr>
                <th className="px-3 py-2.5">Rank</th>
                <th className="px-3 py-2.5">NGO Name</th>
                <th className="px-3 py-2.5">Distance (km)</th>
                <th className="px-3 py-2.5">Capacity</th>
                <th className="px-3 py-2.5">Transport</th>
                <th className="px-3 py-2.5">Predicted Acceptance (%)</th>
                <th className="px-3 py-2.5">Typical Reply (min)</th>
                <th className="px-3 py-2.5">Accepted / Decided</th>
                <th className="px-3 py-2.5">Score</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 bg-white">
              {ranking.ranked_ngos.map((ngo, idx) => (
                <tr key={ngo.ngo_id} className="hover:bg-slate-50">
                  <td className="px-3 py-2.5 font-semibold text-[#0D3B66]">{idx + 1}</td>
                  <td className="px-3 py-2.5 font-medium text-[#0F172A]">{ngo.name}</td>
                  <td className="px-3 py-2.5 text-slate-700">{ngo.distance_km.toFixed(1)}</td>
                  <td className="px-3 py-2.5 text-slate-700">{ngo.capacity}</td>
                  <td className="px-3 py-2.5 text-slate-700">{ngo.vehicle_label}</td>
                  <td className="px-3 py-2.5 font-medium text-[#0F172A]">
                    {ngo.predicted_acceptance_pct.toFixed(1)}%
                  </td>
                  <td className="px-3 py-2.5 text-slate-700">
                    {ngo.smoothed_wait_minutes.toFixed(1)}
                  </td>
                  <td className="px-3 py-2.5 text-slate-700">
                    {ngo.accepted_count} / {ngo.total_decided}
                  </td>
                  <td className="px-3 py-2.5 font-mono text-xs text-slate-700">
                    {ngo.score.toFixed(4)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {actionBanner && (
        <div
          className={`rounded-lg border px-4 py-3 text-sm ${
            actionBanner.kind === 'success'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
              : actionBanner.kind === 'warning'
                ? 'bg-amber-50 border-amber-200 text-amber-900'
                : 'bg-red-50 border-red-200 text-red-900'
          }`}
        >
          <RichText text={actionBanner.text} />
        </div>
      )}

      {/* Live Offer Simulation Controls & Volunteer Dispatch */}
      {selectedListing && selectedListing.status === 'open' && pendingOffer && (
        <div className="rounded-xl border border-slate-200 bg-[#F4F6F9] p-4 space-y-3">
          <h4 className="text-base font-semibold text-[#0F172A]">
            Current Priority Offer #{pendingOffer.escalated_rank}:{' '}
            <span className="text-[#0D3B66]">{pendingOffer.ngo_name}</span> (awaiting reply)
          </h4>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <button
              type="button"
              disabled={busy}
              onClick={() => handleRespond('accepted')}
              className="rounded-lg bg-[#0D3B66] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#092b4c] disabled:opacity-60 transition-colors cursor-pointer"
            >
              ✅ Simulate NGO Accept
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => handleRespond('declined')}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-[#0F172A] hover:bg-slate-50 disabled:opacity-60 transition-colors cursor-pointer"
            >
              ❌ Simulate NGO Decline
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={handleEscalate}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2.5 text-sm font-medium text-[#0F172A] hover:bg-slate-50 disabled:opacity-60 transition-colors cursor-pointer"
            >
              ⏳ Simulate NGO Ignore (15m Escalate)
            </button>
          </div>
        </div>
      )}

      {selectedListing && selectedListing.status === 'claimed' && (
        <div className="rounded-xl border border-slate-200 bg-[#F4F6F9] p-4 space-y-3">
          {needsVolunteer && acceptedOffer && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              <strong>{acceptedOffer.ngo_name}</strong> does not have its own pickup vehicle. Assign
              a volunteer driver from the Mysuru pool below:
            </div>
          )}

          <div>
            <label className="block text-sm font-medium text-[#0F172A] mb-1.5">
              Pickup Transport
            </label>
            <select
              value={chosenDriver}
              onChange={(e) =>
                setAssignedVolunteers((prev) => ({
                  ...prev,
                  [selectedListing.id]: e.target.value,
                }))
              }
              className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-[#0F172A] focus:border-[#0D3B66] focus:outline-none"
            >
              {volunteerOptions.map((opt) => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
          </div>

          <button
            type="button"
            disabled={busy}
            onClick={handleConfirmDelivery}
            className="rounded-lg bg-[#0D3B66] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#092b4c] disabled:opacity-60 transition-colors cursor-pointer"
          >
            🚚 Confirm Pickup &amp; Delivery Complete
          </button>
        </div>
      )}

      {/* Offer Learning & Escalation Trail */}
      {selectedListing && selectedListing.offers.length > 0 && (
        <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
          <button
            type="button"
            onClick={() => setTrailOpen((prev) => !prev)}
            className="w-full flex items-center justify-between px-4 py-3 text-left text-sm font-medium text-[#0F172A] hover:bg-slate-50 cursor-pointer"
          >
            <span>Offer Learning &amp; Escalation Trail</span>
            {trailOpen ? (
              <ChevronDown className="w-4 h-4 text-slate-500" />
            ) : (
              <ChevronRight className="w-4 h-4 text-slate-500" />
            )}
          </button>
          {trailOpen && (
            <div className="overflow-x-auto border-t border-slate-200">
              <table className="min-w-full divide-y divide-slate-200 text-xs">
                <thead className="bg-[#F4F6F9] text-left font-semibold text-slate-600">
                  <tr>
                    <th className="px-3 py-2">escalated_rank</th>
                    <th className="px-3 py-2">ngo_name</th>
                    <th className="px-3 py-2">status</th>
                    <th className="px-3 py-2">reply_minutes</th>
                    <th className="px-3 py-2">created_at</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {selectedListing.offers.map((offer) => (
                    <tr key={offer.id}>
                      <td className="px-3 py-2">{offer.escalated_rank}</td>
                      <td className="px-3 py-2 font-medium text-[#0F172A]">{offer.ngo_name}</td>
                      <td className="px-3 py-2">{offer.status}</td>
                      <td className="px-3 py-2">
                        {offer.reply_minutes !== null ? offer.reply_minutes.toFixed(1) : '—'}
                      </td>
                      <td className="px-3 py-2 font-mono">{offer.created_at}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

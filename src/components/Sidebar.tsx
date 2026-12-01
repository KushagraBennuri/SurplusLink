import React, { useState } from 'react';
import { ChevronDown, ChevronRight, RotateCcw } from 'lucide-react';
import type { NgoRecord, NotificationItem, VolunteerProfile } from '../types';

interface SidebarProps {
  notifications: NotificationItem[];
  ngos: NgoRecord[];
  volunteers: VolunteerProfile[];
  onToggleNgoVerified: (ngoId: number, verified: boolean) => Promise<void>;
  onResetDemoData: () => Promise<void>;
  resetting: boolean;
  resetMessage: string | null;
}

interface AccordionProps {
  title: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}

const Accordion: React.FC<AccordionProps> = ({ title, defaultOpen = false, children }) => {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className="w-full flex items-center justify-between px-3 py-2.5 text-left text-sm font-medium text-[#0F172A] hover:bg-slate-50 transition-colors"
      >
        <span>{title}</span>
        {open ? (
          <ChevronDown className="w-4 h-4 text-slate-500 shrink-0" />
        ) : (
          <ChevronRight className="w-4 h-4 text-slate-500 shrink-0" />
        )}
      </button>
      {open && <div className="px-3 pb-3 pt-1 border-t border-slate-100 text-sm">{children}</div>}
    </div>
  );
};

export const Sidebar: React.FC<SidebarProps> = ({
  notifications,
  ngos,
  volunteers,
  onToggleNgoVerified,
  onResetDemoData,
  resetting,
  resetMessage,
}) => {
  return (
    <aside className="w-full lg:w-80 shrink-0 bg-[#F4F6F9] border-b lg:border-b-0 lg:border-r border-slate-200 p-4 flex flex-col gap-3">
      <div>
        <h2 className="text-lg font-bold text-[#0F172A] tracking-tight">🍱 SurplusLink Mysuru</h2>
        <p className="text-xs text-slate-500 mt-0.5">
          Byte Crew • Team ID: <code className="bg-slate-200/70 px-1 py-0.5 rounded text-[#0D3B66]">26NGB20260</code> • VVCE
        </p>
      </div>

      <Accordion title={`🔔 Notifications (${notifications.length})`} defaultOpen={true}>
        {notifications.length === 0 ? (
          <p className="text-xs text-slate-500">No recent events yet.</p>
        ) : (
          <div className="space-y-2.5 mt-1">
            {notifications.map((item, idx) => {
              const icon =
                item.kind === 'success' ? '✅' : item.kind === 'warning' ? '⚠️' : '🕒';
              return (
                <div key={idx} className="text-xs leading-relaxed border-b border-slate-100 pb-2 last:border-b-0 last:pb-0">
                  <div className="font-semibold text-[#0F172A]">
                    {item.timestamp} {icon}
                  </div>
                  <div className="text-slate-600 mt-0.5">{item.text}</div>
                </div>
              );
            })}
          </div>
        )}
      </Accordion>

      <Accordion title="🛡️ Admin: Verified NGOs" defaultOpen={false}>
        <p className="text-xs text-slate-500 mb-2">
          Unverified NGOs are blocked from claiming surplus.
        </p>
        <div className="space-y-2">
          {ngos.map((ngo) => (
            <label
              key={ngo.id}
              className="flex items-center gap-2 text-xs text-[#0F172A] cursor-pointer select-none"
            >
              <input
                type="checkbox"
                checked={ngo.is_verified}
                onChange={(e) => onToggleNgoVerified(ngo.id, e.target.checked)}
                className="rounded border-slate-300 text-[#0D3B66] focus:ring-[#0D3B66] h-4 w-4 accent-[#0D3B66]"
              />
              <span>
                {ngo.name} ({ngo.distance_km.toFixed(1)} km)
              </span>
            </label>
          ))}
        </div>
      </Accordion>

      <Accordion title="🚐 Mysuru Volunteer Pool" defaultOpen={false}>
        <ul className="space-y-1.5 text-xs text-slate-700 list-disc pl-4">
          {volunteers.map((vol) => (
            <li key={vol.name}>
              <strong className="text-[#0F172A]">{vol.name}</strong> ({vol.vehicle}) —{' '}
              <em className="text-slate-500">{vol.area}</em>
            </li>
          ))}
        </ul>
      </Accordion>

      <Accordion title="🎤 3-Minute Judge Walkthrough" defaultOpen={false}>
        <ol className="space-y-2 text-xs text-slate-700 list-decimal pl-4 leading-relaxed">
          <li>
            <strong className="text-[#0F172A]">Tab 1 (Perceive)</strong>: Click{' '}
            <em>Sample: 30 Boxes Veg Biryani</em> → <em>Auto-fill with AI</em> →{' '}
            <em>Confirm &amp; Post</em> (or test <em>Refuse Expired Food</em>).
          </li>
          <li>
            <strong className="text-[#0F172A]">Tab 2 (Decide &amp; Learn)</strong>: Show judges why{' '}
            <strong className="text-[#0F172A]">Hope Kitchen (1.0 km)</strong> is demoted below
            reliable NGOs, then click <strong className="text-[#0F172A]">Ignore (15m Escalate)</strong>{' '}
            and <strong className="text-[#0F172A]">Accept</strong> to watch ML stats adapt live.
          </li>
          <li>
            <strong className="text-[#0F172A]">Tab 3 (Explain &amp; Prove)</strong>: Show{' '}
            <strong className="text-[#0F172A]">30-Day Meals Chart</strong>,{' '}
            <strong className="text-[#0F172A]">Weekday Forecast vs. Simple Avg</strong>, and{' '}
            <strong className="text-[#0F172A]">Run 400-Donation Simulation</strong>.
          </li>
        </ol>
      </Accordion>

      <hr className="border-slate-200 my-1" />

      <button
        type="button"
        disabled={resetting}
        onClick={onResetDemoData}
        className="w-full inline-flex items-center justify-center gap-2 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-[#0F172A] hover:bg-slate-50 active:bg-slate-100 disabled:opacity-50 transition-colors cursor-pointer"
      >
        <RotateCcw className={`w-4 h-4 ${resetting ? 'animate-spin' : ''}`} />
        <span>🔄 Reset Demo Data (Re-seed Mysuru)</span>
      </button>

      {resetMessage && (
        <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-3 py-2 text-xs text-emerald-800">
          {resetMessage}
        </div>
      )}
    </aside>
  );
};

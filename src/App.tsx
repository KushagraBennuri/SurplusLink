import React, { useCallback, useEffect, useState } from 'react';
import { Sidebar } from './components/Sidebar';
import { Tab1Perceive } from './components/Tab1Perceive';
import { Tab2Decide } from './components/Tab2Decide';
import { Tab3Explain } from './components/Tab3Explain';
import type { AppState, SimulationResult } from './types';

type TabKey = 'perceive' | 'decide' | 'explain';

export function App() {
  const [appState, setAppState] = useState<AppState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<TabKey>('perceive');
  const [simResults, setSimResults] = useState<SimulationResult | null>(null);
  const [resetting, setResetting] = useState(false);
  const [resetMessage, setResetMessage] = useState<string | null>(null);

  const loadState = useCallback(async () => {
    try {
      const res = await fetch('/api/state');
      if (!res.ok) throw new Error(`Server returned ${res.status}`);
      const data: AppState = await res.json();
      setAppState(data);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load application data.');
    }
  }, []);

  useEffect(() => {
    loadState();
  }, [loadState]);

  const handleToggleNgoVerified = async (ngoId: number, isVerified: boolean) => {
    const res = await fetch(`/api/ngos/${ngoId}/verify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_verified: isVerified }),
    });
    const data = await res.json();
    if (data.state) setAppState(data.state);
  };

  const handleResetDemoData = async () => {
    setResetting(true);
    setResetMessage(null);
    try {
      const res = await fetch('/api/reset', { method: 'POST' });
      const data = await res.json();
      if (data.state) setAppState(data.state);
      setSimResults(null);
      setResetMessage(data.message || 'Fresh Mysuru demo dataset restored!');
    } finally {
      setResetting(false);
    }
  };

  if (error) {
    return (
      <div className="min-h-screen flex items-center justify-center p-6 bg-white text-[#0F172A]">
        <div className="max-w-md rounded-xl border border-red-200 bg-red-50 p-5 text-sm text-red-900 space-y-2">
          <div className="font-semibold">Failed to load SurplusLink Mysuru</div>
          <div>{error}</div>
          <button
            type="button"
            onClick={loadState}
            className="rounded-lg bg-[#0D3B66] px-4 py-2 text-white text-xs font-medium cursor-pointer"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (!appState) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-white text-slate-500 text-sm">
        Loading SurplusLink Mysuru...
      </div>
    );
  }

  const ngoStateVersion = appState.ngos
    .map((n) => `${n.id}:${n.is_verified ? 1 : 0}`)
    .join(',') + `|${appState.modelInfo.total_offers}|${appState.impact.deliveries}`;

  return (
    <div className="min-h-screen flex flex-col lg:flex-row bg-white text-[#0F172A]">
      <Sidebar
        notifications={appState.notifications}
        ngos={appState.ngos}
        volunteers={appState.volunteers}
        onToggleNgoVerified={handleToggleNgoVerified}
        onResetDemoData={handleResetDemoData}
        resetting={resetting}
        resetMessage={resetMessage}
      />

      <main className="flex-1 min-w-0 p-5 lg:p-8 max-w-7xl mx-auto w-full space-y-6">
        {/* Header */}
        <header>
          <h1 className="text-2xl lg:text-3xl font-bold text-[#0F172A] tracking-tight">
            SurplusLink Mysuru — Intelligent Surplus Food Redistribution
          </h1>
          <p className="text-sm text-slate-500 mt-1">
            Closed-Loop Intelligent System: Perceive → Predict → Decide → Act → Learn → Explain
          </p>
        </header>

        {/* Top-level Impact Metrics */}
        <section className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Meals Delivered</div>
            <div className="text-2xl font-bold text-[#0F172A] mt-1">
              {appState.impact.meals_delivered.toLocaleString()}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Food Rescued</div>
            <div className="text-2xl font-bold text-[#0F172A] mt-1">
              {appState.impact.food_rescued_kg.toLocaleString(undefined, {
                minimumFractionDigits: 1,
                maximumFractionDigits: 1,
              })}{' '}
              kg
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">CO2e Avoided</div>
            <div className="text-2xl font-bold text-[#0F172A] mt-1">
              {appState.impact.co2e_avoided_kg.toLocaleString(undefined, {
                minimumFractionDigits: 1,
                maximumFractionDigits: 1,
              })}{' '}
              kg
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Confirmed Deliveries</div>
            <div className="text-2xl font-bold text-[#0F172A] mt-1">
              {appState.impact.deliveries}
            </div>
          </div>
        </section>

        {/* 3-Tab Navigation */}
        <nav className="border-b border-slate-200 flex gap-1 overflow-x-auto">
          {(
            [
              ['perceive', '1. Perceive & Post Surplus'],
              ['decide', '2. Predict, Decide & Learn'],
              ['explain', '3. Explain & Prove (Impact & Sim)'],
            ] as const
          ).map(([key, label]) => {
            const active = activeTab === key;
            return (
              <button
                key={key}
                type="button"
                onClick={() => setActiveTab(key)}
                className={`px-4 py-2.5 text-sm font-medium border-b-2 whitespace-nowrap transition-colors cursor-pointer ${
                  active
                    ? 'border-[#0D3B66] text-[#0D3B66]'
                    : 'border-transparent text-slate-600 hover:text-[#0F172A] hover:border-slate-300'
                }`}
              >
                {label}
              </button>
            );
          })}
        </nav>

        {/* Active Tab View */}
        <div className="pt-1">
          {activeTab === 'perceive' && (
            <Tab1Perceive donors={appState.donors} onStateUpdated={setAppState} />
          )}
          {activeTab === 'decide' && (
            <Tab2Decide
              activeListings={appState.activeListings}
              volunteers={appState.volunteers}
              ngoStateVersion={ngoStateVersion}
              onStateUpdated={setAppState}
            />
          )}
          {activeTab === 'explain' && (
            <Tab3Explain
              meals30Days={appState.meals30Days}
              modelInfo={appState.modelInfo}
              forecast={appState.forecast}
              simResults={simResults}
              onSimResults={setSimResults}
            />
          )}
        </div>
      </main>
    </div>
  );
}

export default App;

import React, { useState } from 'react';
import { Loader2 } from 'lucide-react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { DailyMealsPoint, ForecastResponse, ModelInfo, SimulationResult } from '../types';

interface Tab3ExplainProps {
  meals30Days: DailyMealsPoint[];
  modelInfo: ModelInfo;
  forecast: ForecastResponse;
  simResults: SimulationResult | null;
  onSimResults: (res: SimulationResult) => void;
}

export const Tab3Explain: React.FC<Tab3ExplainProps> = ({
  meals30Days,
  modelInfo,
  forecast,
  simResults,
  onSimResults,
}) => {
  const [simRunning, setSimRunning] = useState(false);

  const handleRunSimulation = async () => {
    setSimRunning(true);
    try {
      const res = await fetch('/api/simulation', { method: 'POST' });
      const data: SimulationResult = await res.json();
      onSimResults(data);
    } finally {
      setSimRunning(false);
    }
  };

  const maeDelta = forecast.backtest_mae - forecast.simple_avg_mae;
  const maeDeltaBetter = maeDelta <= 0;

  return (
    <div className="space-y-6">
      <h3 className="text-lg font-semibold text-[#0F172A]">
        3. Explain &amp; Prove — Impact, Forecast vs. Simple Average &amp; 400-Donation Simulation
      </h3>

      {/* 30-Day Meals Chart */}
      <section className="space-y-2">
        <h4 className="text-base font-semibold text-[#0F172A]">
          Meals Delivered in the Last 30 Days
        </h4>
        <div className="h-64 w-full rounded-lg border border-slate-200 bg-white p-3">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={meals30Days} margin={{ top: 8, right: 12, left: 0, bottom: 8 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
              <XAxis
                dataKey="date"
                tick={{ fontSize: 11, fill: '#475569' }}
                tickFormatter={(val: string) => val.slice(5)}
                interval={4}
              />
              <YAxis tick={{ fontSize: 11, fill: '#475569' }} />
              <Tooltip />
              <Bar dataKey="meals_delivered" name="Meals Delivered" fill="#0D3B66" radius={[3, 3, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
        <p className="text-xs text-slate-500">
          Impact estimates assume 0.4 kg of food per meal and 2.5 kg CO2e avoided per kg rescued
          (FAO).
        </p>
      </section>

      <hr className="border-slate-200" />

      {/* Classifier Metrics */}
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
          <div className="text-xs font-medium text-slate-500">Classifier</div>
          <div className="text-xl font-bold text-[#0F172A] mt-1">Logistic Regression</div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
          <div className="text-xs font-medium text-slate-500">Test Accuracy</div>
          <div className="text-xl font-bold text-[#0F172A] mt-1">
            {modelInfo.test_accuracy !== null
              ? `${(modelInfo.test_accuracy * 100).toFixed(1)}%`
              : 'N/A'}
          </div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
          <div className="text-xs font-medium text-slate-500">Train / Test Split</div>
          <div className="text-xl font-bold text-[#0F172A] mt-1">
            {modelInfo.train_size} / {modelInfo.test_size}
          </div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
          <div className="text-xs font-medium text-slate-500">Decided Historical Offers</div>
          <div className="text-xl font-bold text-[#0F172A] mt-1">{modelInfo.total_offers}</div>
        </div>
      </section>

      <hr className="border-slate-200" />

      {/* Tomorrow's Surplus Forecast */}
      <section className="space-y-4">
        <h4 className="text-base font-semibold text-[#0F172A]">
          Tomorrow&apos;s Surplus Forecast ({forecast.tomorrow_weekday})
        </h4>
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Weekday Forecast</div>
            <div className="text-xl font-bold text-[#0F172A] mt-1">
              {forecast.tomorrow_forecast_meals.toFixed(1)} meals
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Zero-Surplus Days Counted</div>
            <div className="text-xl font-bold text-[#0F172A] mt-1">
              {forecast.tomorrow_zero_days} / {forecast.tomorrow_total_days}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Weekday Forecaster MAE</div>
            <div className="text-xl font-bold text-[#0F172A] mt-1">
              {forecast.backtest_mae.toFixed(1)} meals
            </div>
            <div
              className={`text-xs font-medium mt-1 ${
                maeDeltaBetter ? 'text-emerald-700' : 'text-red-700'
              }`}
            >
              {maeDelta > 0 ? '+' : ''}
              {maeDelta.toFixed(1)} vs. Simple Avg ({forecast.simple_avg_mae.toFixed(1)})
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
            <div className="text-xs font-medium text-slate-500">Beats Simple Average?</div>
            <div className="text-xl font-bold text-[#0F172A] mt-1">
              {forecast.beats_simple_average ? 'YES' : 'CLOSE'}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="space-y-2">
            <p className="text-xs text-slate-500">
              Same-Weekday Averages (counting zero-surplus days to avoid upward bias)
            </p>
            <div className="h-64 w-full rounded-lg border border-slate-200 bg-white p-3">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart
                  data={forecast.weekday_table}
                  margin={{ top: 8, right: 12, left: 0, bottom: 8 }}
                >
                  <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                  <XAxis
                    dataKey="weekday"
                    tick={{ fontSize: 11, fill: '#475569' }}
                    tickFormatter={(val: string) => val.slice(0, 3)}
                  />
                  <YAxis tick={{ fontSize: 11, fill: '#475569' }} />
                  <Tooltip />
                  <Bar dataKey="avg_meals" name="Avg Meals" fill="#0D3B66" radius={[3, 3, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="space-y-2">
            <p className="text-xs text-slate-500">
              Back-Test: Same-Weekday Forecaster vs. Simple Overall Average
            </p>
            <div className="max-h-64 overflow-auto rounded-lg border border-slate-200">
              <table className="min-w-full divide-y divide-slate-200 text-xs">
                <thead className="bg-[#F4F6F9] text-left font-semibold text-slate-600 sticky top-0">
                  <tr>
                    <th className="px-2.5 py-2">Date</th>
                    <th className="px-2.5 py-2">Weekday</th>
                    <th className="px-2.5 py-2">Actual</th>
                    <th className="px-2.5 py-2">Wkday Fcst</th>
                    <th className="px-2.5 py-2">Simple Avg</th>
                    <th className="px-2.5 py-2">Wkday Err</th>
                    <th className="px-2.5 py-2">Simple Err</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {forecast.backtest_table.map((row, idx) => (
                    <tr key={idx} className="hover:bg-slate-50">
                      <td className="px-2.5 py-1.5 font-mono">{row.Date}</td>
                      <td className="px-2.5 py-1.5">{row.Weekday.slice(0, 3)}</td>
                      <td className="px-2.5 py-1.5 font-medium">{row['Actual Meals']}</td>
                      <td className="px-2.5 py-1.5">{row['Weekday Forecast']}</td>
                      <td className="px-2.5 py-1.5">{row['Simple Avg Baseline']}</td>
                      <td className="px-2.5 py-1.5">{row['Weekday Abs Error']}</td>
                      <td className="px-2.5 py-1.5">{row['Simple Avg Abs Error']}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </section>

      <hr className="border-slate-200" />

      {/* 400-Donation Multi-Seed Simulation */}
      <section className="space-y-4">
        <h4 className="text-base font-semibold text-[#0F172A]">
          400-Donation Multi-Seed Simulation (Proving Lower Waiting Time)
        </h4>
        <button
          type="button"
          disabled={simRunning}
          onClick={handleRunSimulation}
          className="inline-flex items-center gap-2 rounded-lg bg-[#0D3B66] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#092b4c] disabled:opacity-60 transition-colors cursor-pointer"
        >
          {simRunning && <Loader2 className="w-4 h-4 animate-spin" />}
          <span>
            {simRunning
              ? 'Running 400-donation simulation across 5 random seeds...'
              : 'Run 400-Donation Simulation'}
          </span>
        </button>

        {simResults ? (
          <div className="space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
                <div className="text-xs font-medium text-slate-500">
                  Smart Matching Avg Wait Time
                </div>
                <div className="text-2xl font-bold text-[#0F172A] mt-1">
                  {simResults.smart_avg_wait_min} min
                </div>
                <div className="text-xs font-medium text-emerald-700 mt-1">
                  {(simResults.smart_avg_wait_min - simResults.baseline_avg_wait_min).toFixed(1)}{' '}
                  min vs. Distance-Only ({simResults.baseline_avg_wait_min} min)
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
                <div className="text-xs font-medium text-slate-500">Byte Crew Rescue Rate</div>
                <div className="text-2xl font-bold text-[#0F172A] mt-1">
                  {simResults.smart_rescue_pct}%
                </div>
                <div className="text-xs font-medium text-emerald-700 mt-1">
                  +{simResults.rescue_gain_pct}% vs. Distance-Only
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 bg-[#F4F6F9] p-4">
                <div className="text-xs font-medium text-slate-500">Extra Meals Rescued / 400</div>
                <div className="text-2xl font-bold text-[#0F172A] mt-1">
                  +{simResults.extra_meals_per_400.toLocaleString()} meals
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              <div className="h-60 w-full rounded-lg border border-slate-200 bg-white p-3">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={simResults.comparison_table}
                    margin={{ top: 8, right: 12, left: 0, bottom: 8 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                    <XAxis dataKey="Strategy" tick={{ fontSize: 11, fill: '#475569' }} />
                    <YAxis tick={{ fontSize: 11, fill: '#475569' }} />
                    <Tooltip />
                    <Bar
                      dataKey="Avg Time to Claim (min)"
                      fill="#0D3B66"
                      radius={[4, 4, 0, 0]}
                    />
                  </BarChart>
                </ResponsiveContainer>
              </div>

              <div className="overflow-x-auto rounded-lg border border-slate-200 self-start">
                <table className="min-w-full divide-y divide-slate-200 text-sm">
                  <thead className="bg-[#F4F6F9] text-left text-xs font-semibold text-slate-600">
                    <tr>
                      <th className="px-3 py-2.5">Strategy</th>
                      <th className="px-3 py-2.5">Rescue Rate (%)</th>
                      <th className="px-3 py-2.5">Avg Time to Claim (min)</th>
                      <th className="px-3 py-2.5">Meals Rescued (per 400)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 bg-white">
                    {simResults.comparison_table.map((row) => (
                      <tr key={row.Strategy}>
                        <td className="px-3 py-2.5 font-medium text-[#0F172A]">{row.Strategy}</td>
                        <td className="px-3 py-2.5">{row['Rescue Rate (%)']}%</td>
                        <td className="px-3 py-2.5">{row['Avg Time to Claim (min)']} min</td>
                        <td className="px-3 py-2.5">
                          {row['Meals Rescued (per 400)'].toLocaleString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        ) : (
          <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
            Click <strong>Run 400-Donation Simulation</strong> above to prove smart matching cuts
            waiting time compared to distance-only rules.
          </div>
        )}
      </section>
    </div>
  );
};

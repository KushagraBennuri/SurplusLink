/**
 * Same-weekday surplus forecasting and 400-listing multi-seed simulation
 * faithfully migrated from simulation.py.
 */

import {
  getAllDailySurplusRows,
  getNgoStats,
  getWeekdayName,
  getWeekdaySurplusAverage,
  WEEKDAYS,
} from './db.ts';
import { rankNgosWithMl, trainAcceptanceModel } from './mlEngine.ts';
import { SeededRng } from './seed.ts';
import type {
  BacktestRow,
  ForecastResponse,
  SimulationComparisonRow,
  SimulationResult,
  SimulationSeedRow,
  WeekdayAverage,
} from './types.ts';

function roundTo(val: number, decimals: number): number {
  const f = Math.pow(10, decimals);
  return Math.round(val * f) / f;
}

export function computeWeekdayForecasts(): WeekdayAverage[] {
  return WEEKDAYS.map((day) => getWeekdaySurplusAverage(day));
}

export function forecastTomorrowAndBacktest(options?: {
  referenceDate?: Date;
  lookbackDays?: number;
}): ForecastResponse {
  const today = options?.referenceDate ?? new Date();
  const lookbackDays = options?.lookbackDays ?? 14;
  const tomorrowDate = new Date(today.getTime() + 86400 * 1000);
  const tomorrowWeekday = getWeekdayName(tomorrowDate);

  const weekdayTable = computeWeekdayForecasts();
  const avgByWeekday = new Map<string, number>(
    weekdayTable.map((row) => [row.weekday, row.avg_meals]),
  );
  const tomorrowInfo = getWeekdaySurplusAverage(tomorrowWeekday);

  const allDailyRows = getAllDailySurplusRows();
  const simpleOverallAvg =
    allDailyRows.length > 0
      ? roundTo(
          allDailyRows.reduce((sum, r) => sum + r.actual_meals, 0) / allDailyRows.length,
          1,
        )
      : 0.0;

  const dailyRows = allDailyRows.slice(0, lookbackDays).reverse();
  const backtestRecords: BacktestRow[] = dailyRows.map((r) => {
    const actual = r.actual_meals;
    const weekdayForecast = roundTo(avgByWeekday.get(r.weekday) ?? 0.0, 1);
    return {
      Date: r.day_date,
      Weekday: r.weekday,
      'Actual Meals': actual,
      'Weekday Forecast': weekdayForecast,
      'Simple Avg Baseline': simpleOverallAvg,
      'Weekday Abs Error': roundTo(Math.abs(actual - weekdayForecast), 1),
      'Simple Avg Abs Error': roundTo(Math.abs(actual - simpleOverallAvg), 1),
    };
  });

  const mae =
    backtestRecords.length > 0
      ? roundTo(
          backtestRecords.reduce((s, r) => s + r['Weekday Abs Error'], 0) /
            backtestRecords.length,
          2,
        )
      : 0.0;
  const simpleMae =
    backtestRecords.length > 0
      ? roundTo(
          backtestRecords.reduce((s, r) => s + r['Simple Avg Abs Error'], 0) /
            backtestRecords.length,
          2,
        )
      : 0.0;

  return {
    tomorrow_weekday: tomorrowWeekday,
    tomorrow_forecast_meals: tomorrowInfo.avg_meals,
    tomorrow_zero_days: tomorrowInfo.zero_surplus_days,
    tomorrow_total_days: tomorrowInfo.total_days,
    simple_overall_avg: simpleOverallAvg,
    weekday_table: weekdayTable,
    backtest_table: backtestRecords,
    backtest_mae: mae,
    simple_avg_mae: simpleMae,
    beats_simple_average: mae <= simpleMae,
  };
}

export function run400ListingSimulation(
  nListings = 400,
  seeds: number[] = [7, 21, 42, 84, 128],
): SimulationResult {
  const ngoStats = getNgoStats();
  const modelBundle = trainAcceptanceModel();

  const trueProbs = new Map<string, number>();
  for (const ngo of ngoStats) {
    trueProbs.set(ngo.name, Math.max(0.08, Math.min(0.95, ngo.raw_acceptance_rate)));
  }

  const seedResults: SimulationSeedRow[] = [];

  for (const seed of seeds) {
    const rng = new SeededRng(seed);
    let baselineRescued = 0;
    let baselineMeals = 0;
    let baselineWaitTotal = 0.0;

    let smartRescued = 0;
    let smartMeals = 0;
    let smartWaitTotal = 0.0;

    for (let i = 0; i < nListings; i++) {
      const qty = rng.randint(25, 95);
      const weekday = rng.choice(WEEKDAYS);
      const hour = rng.choice([14, 15, 20, 21, 22]);
      const safeMinutes = rng.choice([180.0, 210.0, 240.0]);

      const eligible = ngoStats.filter((n) => n.capacity >= qty);
      if (eligible.length === 0) continue;

      // Strategy 1: Baseline (Nearest distance first, no ML demotion, slow manual retry)
      const nearestFirst = [...eligible].sort((a, b) => a.distance_km - b.distance_km);
      const chosenBase = nearestFirst[0];
      if (rng.random() < (trueProbs.get(chosenBase.name) ?? 0.5)) {
        baselineRescued++;
        baselineMeals += qty;
        baselineWaitTotal += rng.uniform(5.0, 12.0);
      } else {
        if (
          nearestFirst.length > 1 &&
          safeMinutes >= 180 &&
          rng.random() < (trueProbs.get(nearestFirst[1].name) ?? 0.5) * 0.55
        ) {
          baselineRescued++;
          baselineMeals += qty;
          baselineWaitTotal += rng.uniform(35.0, 55.0);
        } else {
          baselineWaitTotal += 45.0;
        }
      }

      // Strategy 2: Byte Crew (ML Ranking + 15-min Auto-Escalation)
      const mlRanked = rankNgosWithMl({
        quantity: qty,
        weekday,
        hourOfDay: hour,
        modelBundle,
      }).ranked_ngos;

      let elapsed = 0.0;
      let claimed = false;
      for (const ngo of mlRanked.slice(0, 3)) {
        if (elapsed + 15.0 > safeMinutes) break;
        if (rng.random() < (trueProbs.get(ngo.name) ?? 0.5)) {
          const reply = rng.uniform(3.0, Math.min(11.0, ngo.avg_reply_minutes + 2.0));
          smartRescued++;
          smartMeals += qty;
          smartWaitTotal += elapsed + reply;
          claimed = true;
          break;
        }
        elapsed += 15.0;
      }
      if (!claimed) {
        smartWaitTotal += elapsed;
      }
    }

    seedResults.push({
      seed,
      baseline_rescue_pct: roundTo((baselineRescued / nListings) * 100.0, 1),
      smart_rescue_pct: roundTo((smartRescued / nListings) * 100.0, 1),
      baseline_meals: baselineMeals,
      smart_meals: smartMeals,
      baseline_avg_wait_min: roundTo(baselineWaitTotal / nListings, 1),
      smart_avg_wait_min: roundTo(smartWaitTotal / nListings, 1),
    });
  }

  const mean = (arr: number[]) => arr.reduce((s, v) => s + v, 0) / arr.length;
  const avgBasePct = roundTo(mean(seedResults.map((r) => r.baseline_rescue_pct)), 1);
  const avgSmartPct = roundTo(mean(seedResults.map((r) => r.smart_rescue_pct)), 1);
  const avgBaseWait = roundTo(mean(seedResults.map((r) => r.baseline_avg_wait_min)), 1);
  const avgSmartWait = roundTo(mean(seedResults.map((r) => r.smart_avg_wait_min)), 1);
  const avgBaseMeals = Math.round(mean(seedResults.map((r) => r.baseline_meals)));
  const avgSmartMeals = Math.round(mean(seedResults.map((r) => r.smart_meals)));

  const comparisonTable: SimulationComparisonRow[] = [
    {
      Strategy: 'Proximity-Only (Baseline)',
      'Rescue Rate (%)': avgBasePct,
      'Avg Time to Claim (min)': avgBaseWait,
      'Meals Rescued (per 400)': avgBaseMeals,
    },
    {
      Strategy: 'Byte Crew (ML + 15m Escalation)',
      'Rescue Rate (%)': avgSmartPct,
      'Avg Time to Claim (min)': avgSmartWait,
      'Meals Rescued (per 400)': avgSmartMeals,
    },
  ];

  return {
    n_listings: nListings,
    seeds,
    comparison_table: comparisonTable,
    per_seed_table: seedResults,
    baseline_rescue_pct: avgBasePct,
    smart_rescue_pct: avgSmartPct,
    rescue_gain_pct: roundTo(avgSmartPct - avgBasePct, 1),
    baseline_avg_wait_min: avgBaseWait,
    smart_avg_wait_min: avgSmartWait,
    extra_meals_per_400: avgSmartMeals - avgBaseMeals,
  };
}

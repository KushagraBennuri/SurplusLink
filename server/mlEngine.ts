/**
 * Logistic Regression acceptance classifier and transparent NGO ranking engine
 * faithfully migrated from ml_engine.py (Pure TypeScript IRLS/L2 Logistic Regression).
 */

import { getNgoStats, getOfferHistory, getWeekdayName, WEEKDAYS } from './db.ts';
import { SeededRng } from './seed.ts';
import type { OfferHistoryRow, RankedNgo } from './types.ts';

interface FittedModel {
  ngoCategories: string[];
  weekdayCategories: string[];
  numMeans: [number, number, number];
  numStds: [number, number, number];
  weights: number[];
}

export interface AcceptanceModelBundle {
  trained: boolean;
  model: FittedModel | null;
  train_accuracy: number | null;
  test_accuracy: number | null;
  train_size: number;
  test_size: number;
  total_offers: number;
  acceptance_base_rate?: number;
  note: string;
}

function sigmoid(z: number): number {
  if (z >= 0) {
    const ez = Math.exp(-z);
    return 1 / (1 + ez);
  }
  const ez = Math.exp(z);
  return ez / (1 + ez);
}

function roundTo(val: number, decimals: number): number {
  const f = Math.pow(10, decimals);
  return Math.round(val * f) / f;
}

function solveLinearSystem(A: number[][], b: number[]): number[] {
  const n = b.length;
  const M = A.map((row, i) => [...row, b[i]]);

  for (let col = 0; col < n; col++) {
    let pivotRow = col;
    let maxVal = Math.abs(M[col][col]);
    for (let r = col + 1; r < n; r++) {
      const val = Math.abs(M[r][col]);
      if (val > maxVal) {
        maxVal = val;
        pivotRow = r;
      }
    }
    if (pivotRow !== col) {
      const tmp = M[col];
      M[col] = M[pivotRow];
      M[pivotRow] = tmp;
    }

    const pivot = M[col][col];
    if (Math.abs(pivot) < 1e-12) continue;

    for (let r = col + 1; r < n; r++) {
      const factor = M[r][col] / pivot;
      for (let c = col; c <= n; c++) {
        M[r][c] -= factor * M[col][c];
      }
    }
  }

  const x = new Array<number>(n).fill(0);
  for (let i = n - 1; i >= 0; i--) {
    let sum = M[i][n];
    for (let j = i + 1; j < n; j++) {
      sum -= M[i][j] * x[j];
    }
    x[i] = Math.abs(M[i][i]) > 1e-12 ? sum / M[i][i] : 0;
  }
  return x;
}

function buildFeatureVector(
  row: {
    ngo_name: string;
    distance_km: number;
    hour_of_day: number;
    weekday: string;
    quantity: number;
  },
  ngoCategories: string[],
  weekdayCategories: string[],
  numMeans: [number, number, number],
  numStds: [number, number, number],
): number[] {
  // [intercept, one-hot ngo_name..., one-hot weekday..., scaled distance, scaled hour, scaled quantity]
  const vec: number[] = [1.0];
  for (const cat of ngoCategories) {
    vec.push(row.ngo_name === cat ? 1.0 : 0.0);
  }
  for (const wd of weekdayCategories) {
    vec.push(row.weekday === wd ? 1.0 : 0.0);
  }
  vec.push((row.distance_km - numMeans[0]) / numStds[0]);
  vec.push((row.hour_of_day - numMeans[1]) / numStds[1]);
  vec.push((row.quantity - numMeans[2]) / numStds[2]);
  return vec;
}

function fitLogisticRegressionIRLS(X: number[][], y: number[], l2Lambda = 1.0): number[] {
  const n = X.length;
  const d = X[0].length;
  const w = new Array<number>(d).fill(0);

  for (let iter = 0; iter < 25; iter++) {
    const grad = new Array<number>(d).fill(0);
    const H: number[][] = Array.from({ length: d }, () => new Array<number>(d).fill(0));

    for (let i = 0; i < n; i++) {
      let z = 0;
      for (let j = 0; j < d; j++) {
        z += w[j] * X[i][j];
      }
      const p = sigmoid(z);
      const err = p - y[i];
      const weight = Math.max(1e-6, p * (1 - p));

      for (let j = 0; j < d; j++) {
        const xij = X[i][j];
        if (xij === 0) continue;
        grad[j] += err * xij;
        for (let k = j; k < d; k++) {
          const xik = X[i][k];
          if (xik === 0) continue;
          H[j][k] += weight * xij * xik;
        }
      }
    }

    // Symmetrize Hessian & add L2 regularization on non-intercept weights (j >= 1)
    for (let j = 0; j < d; j++) {
      for (let k = 0; k < j; k++) {
        H[j][k] = H[k][j];
      }
      if (j > 0) {
        grad[j] += l2Lambda * w[j];
        H[j][j] += l2Lambda;
      } else {
        H[j][j] += 1e-6;
      }
    }

    const step = solveLinearSystem(H, grad);
    let maxDelta = 0;
    for (let j = 0; j < d; j++) {
      w[j] -= step[j];
      maxDelta = Math.max(maxDelta, Math.abs(step[j]));
    }
    if (maxDelta < 1e-6) break;
  }

  return w;
}

function stratifiedTrainTestSplit(
  rows: OfferHistoryRow[],
  testSize: number,
  seed: number,
): { train: OfferHistoryRow[]; test: OfferHistoryRow[] } {
  const rng = new SeededRng(seed);
  const shuffle = <T>(arr: T[]): T[] => {
    const copy = [...arr];
    for (let i = copy.length - 1; i > 0; i--) {
      const j = Math.floor(rng.random() * (i + 1));
      const tmp = copy[i];
      copy[i] = copy[j];
      copy[j] = tmp;
    }
    return copy;
  };

  const pos = shuffle(rows.filter((r) => r.accepted === 1));
  const neg = shuffle(rows.filter((r) => r.accepted === 0));

  if (pos.length >= 2 && neg.length >= 2) {
    const posTestCount = Math.max(1, Math.round(pos.length * testSize));
    const negTestCount = Math.max(1, Math.round(neg.length * testSize));
    const test = [...pos.slice(0, posTestCount), ...neg.slice(0, negTestCount)];
    const train = [...pos.slice(posTestCount), ...neg.slice(negTestCount)];
    return { train, test };
  }

  const all = shuffle(rows);
  const splitIdx = Math.max(1, Math.round(all.length * testSize));
  return { train: all.slice(splitIdx), test: all.slice(0, splitIdx) };
}

export function trainAcceptanceModel(options?: {
  testSize?: number;
  randomState?: number;
}): AcceptanceModelBundle {
  const testSize = options?.testSize ?? 0.25;
  const randomState = options?.randomState ?? 42;

  const history = getOfferHistory();
  const decided = history.filter((row) =>
    row.offer_status === 'accepted' ||
    row.offer_status === 'declined' ||
    row.offer_status === 'ignored' ||
    row.offer_status === 'expired',
  );

  if (decided.length < 12) {
    return {
      trained: false,
      model: null,
      train_accuracy: null,
      test_accuracy: null,
      train_size: decided.length,
      test_size: 0,
      total_offers: decided.length,
      note: 'Insufficient decided offers for train/test split; using smoothed empirical fallback.',
    };
  }

  const { train, test } = stratifiedTrainTestSplit(decided, testSize, randomState);

  const ngoCategories = Array.from(new Set(train.map((r) => r.ngo_name))).sort();
  const weekdayCategories = Array.from(new Set(train.map((r) => r.weekday))).sort();

  const meanAndStd = (values: number[]): [number, number] => {
    const mean = values.reduce((s, v) => s + v, 0) / values.length;
    const variance = values.reduce((s, v) => s + (v - mean) ** 2, 0) / values.length;
    const std = Math.sqrt(variance);
    return [mean, std > 1e-8 ? std : 1.0];
  };

  const [distMean, distStd] = meanAndStd(train.map((r) => r.distance_km));
  const [hourMean, hourStd] = meanAndStd(train.map((r) => r.hour_of_day));
  const [qtyMean, qtyStd] = meanAndStd(train.map((r) => r.quantity));

  const numMeans: [number, number, number] = [distMean, hourMean, qtyMean];
  const numStds: [number, number, number] = [distStd, hourStd, qtyStd];

  const XTrain = train.map((r) =>
    buildFeatureVector(r, ngoCategories, weekdayCategories, numMeans, numStds),
  );
  const yTrain = train.map((r) => r.accepted);

  const weights = fitLogisticRegressionIRLS(XTrain, yTrain, 1.0);
  const fitted: FittedModel = {
    ngoCategories,
    weekdayCategories,
    numMeans,
    numStds,
    weights,
  };

  const evaluateAcc = (dataset: OfferHistoryRow[]): number => {
    if (dataset.length === 0) return 0;
    let correct = 0;
    for (const r of dataset) {
      const vec = buildFeatureVector(r, ngoCategories, weekdayCategories, numMeans, numStds);
      const z = vec.reduce((s, v, idx) => s + v * weights[idx], 0);
      const pred = sigmoid(z) >= 0.5 ? 1 : 0;
      if (pred === r.accepted) correct++;
    }
    return correct / dataset.length;
  };

  const trainAcc = evaluateAcc(train);
  const testAcc = evaluateAcc(test);
  const baseRate = decided.reduce((s, r) => s + r.accepted, 0) / decided.length;

  return {
    trained: true,
    model: fitted,
    train_accuracy: roundTo(trainAcc, 4),
    test_accuracy: roundTo(testAcc, 4),
    train_size: train.length,
    test_size: test.length,
    total_offers: decided.length,
    acceptance_base_rate: roundTo(baseRate, 4),
    note: 'Logistic Regression trained on NGO, distance, time of day, weekday, and quantity.',
  };
}

export function predictAcceptanceProbability(params: {
  modelBundle: AcceptanceModelBundle | null;
  ngoName: string;
  distanceKm: number;
  hourOfDay: number;
  weekday: string;
  quantity: number;
  fallbackRate?: number;
}): number {
  const model = params.modelBundle?.model;
  if (!model) {
    return params.fallbackRate ?? 0.5;
  }

  const safeWeekday = (WEEKDAYS as readonly string[]).includes(params.weekday)
    ? params.weekday
    : 'Monday';
  const clampedHour = Math.max(12, Math.min(23, params.hourOfDay));

  const vec = buildFeatureVector(
    {
      ngo_name: params.ngoName,
      distance_km: params.distanceKm,
      hour_of_day: clampedHour,
      weekday: safeWeekday,
      quantity: params.quantity,
    },
    model.ngoCategories,
    model.weekdayCategories,
    model.numMeans,
    model.numStds,
  );

  const z = vec.reduce((sum, v, i) => sum + v * model.weights[i], 0);
  const prob = sigmoid(z);
  return Math.max(0.01, Math.min(0.99, prob));
}

function buildPlainEnglishSummary(ranked: RankedNgo[]): string {
  if (ranked.length === 0) {
    return 'No verified NGOs currently have enough capacity for this quantity.';
  }

  const top = ranked[0];
  const lines: string[] = [
    `**${top.name}** is ranked #1 (${Math.round(top.predicted_acceptance_pct)}% predicted acceptance, ` +
      `~${top.smoothed_wait_minutes.toFixed(1)} min reply, ${top.distance_km.toFixed(1)} km away).`,
  ];

  const demotedNearby = ranked
    .slice(1)
    .filter((ngo) => ngo.distance_km < top.distance_km);

  if (demotedNearby.length > 0) {
    const closestDemoted = demotedNearby[0];
    const rankPos = ranked.indexOf(closestDemoted) + 1;
    lines.push(
      `Even though **${closestDemoted.name}** is closer (${closestDemoted.distance_km.toFixed(1)} km), ` +
        `it is demoted to #${rankPos} because its predicted acceptance is only ` +
        `**${Math.round(closestDemoted.predicted_acceptance_pct)}%** with a slow ` +
        `~${closestDemoted.smoothed_wait_minutes.toFixed(1)} min wait—preventing food from spoiling while waiting for a reply.`,
    );
  } else {
    lines.push(
      'Rankings balance predicted acceptance likelihood, smoothed reply speed, vehicle readiness, and distance.',
    );
  }

  return lines.join(' ');
}

export function rankNgosWithMl(params: {
  quantity: number;
  weekday?: string | null;
  hourOfDay?: number | null;
  excludeNgoIds?: Set<number>;
  requireVerified?: boolean;
  modelBundle?: AcceptanceModelBundle | null;
}): {
  ranked_ngos: RankedNgo[];
  why_summary: string;
  model_metrics: {
    trained: boolean;
    train_accuracy: number | null;
    test_accuracy: number | null;
    total_offers: number;
  };
} {
  const now = new Date();
  const resolvedWeekday = params.weekday || getWeekdayName(now);
  const resolvedHour = params.hourOfDay ?? now.getHours();
  const excluded = params.excludeNgoIds ?? new Set<number>();
  const requireVerified = params.requireVerified ?? true;

  const bundle = params.modelBundle ?? trainAcceptanceModel();
  const ngoStats = getNgoStats();
  const ranked: RankedNgo[] = [];

  for (const ngo of ngoStats) {
    if (excluded.has(ngo.ngo_id)) continue;
    if (requireVerified && !ngo.is_verified) continue;
    if (ngo.capacity < params.quantity) continue;

    const mlProb = predictAcceptanceProbability({
      modelBundle: bundle,
      ngoName: ngo.name,
      distanceKm: ngo.distance_km,
      hourOfDay: resolvedHour,
      weekday: resolvedWeekday,
      quantity: params.quantity,
      fallbackRate: ngo.smoothed_acceptance_rate,
    });

    const blendedAcceptance = 0.70 * mlProb + 0.30 * ngo.smoothed_acceptance_rate;
    const decided = ngo.total_decided;
    const smoothedWait = (ngo.avg_reply_minutes * decided + 8.0 * 2.0) / (decided + 2.0);
    const waitingPenalty = (smoothedWait / 15.0) * 0.25;
    const distancePenalty = (ngo.distance_km / 10.0) * 0.15;
    const vehicleBonus = ngo.has_vehicle ? 0.05 : -0.05;

    const score = blendedAcceptance + vehicleBonus - waitingPenalty - distancePenalty;
    const vehicleLabel = ngo.has_vehicle ? 'Has vehicle' : 'Needs volunteer transport';

    const explanation =
      `${ngo.name} (${ngo.distance_km.toFixed(1)} km): ` +
      `${Math.round(blendedAcceptance * 100)}% predicted acceptance, ` +
      `${smoothedWait.toFixed(1)} min smoothed reply, ${vehicleLabel.toLowerCase()}.`;

    ranked.push({
      ...ngo,
      ml_acceptance_pct: roundTo(mlProb * 100.0, 1),
      predicted_acceptance_pct: roundTo(blendedAcceptance * 100.0, 1),
      smoothed_wait_minutes: roundTo(smoothedWait, 1),
      waiting_penalty: roundTo(waitingPenalty, 4),
      distance_penalty: roundTo(distancePenalty, 4),
      score: roundTo(score, 4),
      vehicle_label: vehicleLabel,
      explanation,
    });
  }

  ranked.sort((a, b) => b.score - a.score || a.distance_km - b.distance_km || a.ngo_id - b.ngo_id);

  return {
    ranked_ngos: ranked,
    why_summary: buildPlainEnglishSummary(ranked),
    model_metrics: {
      trained: bundle.trained,
      train_accuracy: bundle.train_accuracy,
      test_accuracy: bundle.test_accuracy,
      total_offers: bundle.total_offers,
    },
  };
}

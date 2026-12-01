export type ListingStatus =
  | 'open'
  | 'claimed'
  | 'delivered'
  | 'expired'
  | 'refused'
  | 'zero_surplus';

export type OfferStatus = 'pending' | 'accepted' | 'declined' | 'ignored' | 'expired';

export interface NgoRecord {
  id: number;
  name: string;
  distance_km: number;
  capacity: number;
  has_vehicle: boolean;
  location: string;
  is_verified: boolean;
}

export interface ListingRecord {
  id: number;
  donor_name: string;
  location: string;
  food_item: string;
  quantity: number;
  is_veg: boolean;
  weekday: string;
  cooked_at: string;
  safe_until: string;
  status: ListingStatus;
}

export interface OfferRecord {
  id: number;
  listing_id: number;
  ngo_id: number;
  status: OfferStatus;
  reply_minutes: number | null;
  escalated_rank: number;
  created_at: string;
}

export interface OfferWithNgo extends OfferRecord {
  ngo_name: string;
  has_vehicle: boolean;
}

export interface OfferHistoryRow {
  offer_id: number;
  listing_id: number;
  ngo_id: number;
  ngo_name: string;
  distance_km: number;
  capacity: number;
  has_vehicle: boolean;
  is_verified: boolean;
  donor_name: string;
  donor_location: string;
  food_item: string;
  quantity: number;
  is_veg: boolean;
  weekday: string;
  cooked_at: string;
  safe_until: string;
  listing_status: ListingStatus;
  offer_status: OfferStatus;
  reply_minutes: number | null;
  escalated_rank: number;
  created_at: string;
  hour_of_day: number;
  accepted: number;
}

export interface NgoStat {
  ngo_id: number;
  name: string;
  distance_km: number;
  capacity: number;
  has_vehicle: boolean;
  location: string;
  is_verified: boolean;
  total_decided: number;
  accepted_count: number;
  ignored_count: number;
  raw_acceptance_rate: number;
  smoothed_acceptance_rate: number;
  avg_reply_minutes: number;
}

export interface RankedNgo extends NgoStat {
  ml_acceptance_pct?: number;
  predicted_acceptance_pct: number;
  smoothed_wait_minutes: number;
  waiting_penalty?: number;
  distance_penalty?: number;
  score: number;
  vehicle_label: string;
  explanation: string;
}

export interface NotificationItem {
  timestamp: string;
  kind: 'success' | 'warning' | 'info';
  text: string;
}

export interface VolunteerProfile {
  name: string;
  vehicle: string;
  area: string;
}

export interface ImpactSummary {
  deliveries: number;
  meals_delivered: number;
  food_rescued_kg: number;
  co2e_avoided_kg: number;
}

export interface DailyMealsPoint {
  date: string;
  meals_delivered: number;
}

export interface WeekdayAverage {
  weekday: string;
  total_days: number;
  zero_surplus_days: number;
  total_meals: number;
  avg_meals: number;
}

export interface BacktestRow {
  Date: string;
  Weekday: string;
  'Actual Meals': number;
  'Weekday Forecast': number;
  'Simple Avg Baseline': number;
  'Weekday Abs Error': number;
  'Simple Avg Abs Error': number;
}

export interface ForecastResponse {
  tomorrow_weekday: string;
  tomorrow_forecast_meals: number;
  tomorrow_zero_days: number;
  tomorrow_total_days: number;
  simple_overall_avg: number;
  weekday_table: WeekdayAverage[];
  backtest_table: BacktestRow[];
  backtest_mae: number;
  simple_avg_mae: number;
  beats_simple_average: boolean;
}

export interface SimulationComparisonRow {
  Strategy: string;
  'Rescue Rate (%)': number;
  'Avg Time to Claim (min)': number;
  'Meals Rescued (per 400)': number;
}

export interface SimulationSeedRow {
  seed: number;
  baseline_rescue_pct: number;
  smart_rescue_pct: number;
  baseline_meals: number;
  smart_meals: number;
  baseline_avg_wait_min: number;
  smart_avg_wait_min: number;
}

export interface SimulationResult {
  n_listings: number;
  seeds: number[];
  comparison_table: SimulationComparisonRow[];
  per_seed_table: SimulationSeedRow[];
  baseline_rescue_pct: number;
  smart_rescue_pct: number;
  rescue_gain_pct: number;
  baseline_avg_wait_min: number;
  smart_avg_wait_min: number;
  extra_meals_per_400: number;
}

export interface IntakeParseResult {
  ok: boolean;
  food_name: string;
  is_veg: boolean;
  quantity: number;
  safe_hours: number;
  source: 'gemini_direct' | 'local_fallback' | 'manual_fallback';
  message: string;
}

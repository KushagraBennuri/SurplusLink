import type {
  DailyMealsPoint,
  ForecastResponse,
  ImpactSummary,
  IntakeParseResult,
  ListingRecord,
  NgoRecord,
  NotificationItem,
  OfferWithNgo,
  RankedNgo,
  SimulationResult,
  VolunteerProfile,
} from '../server/types.ts';

export type {
  DailyMealsPoint,
  ForecastResponse,
  ImpactSummary,
  IntakeParseResult,
  ListingRecord,
  NgoRecord,
  NotificationItem,
  OfferWithNgo,
  RankedNgo,
  SimulationResult,
  VolunteerProfile,
};

export interface ActiveListing extends ListingRecord {
  mins_left: number;
  offers: OfferWithNgo[];
}

export interface ModelInfo {
  trained: boolean;
  train_accuracy: number | null;
  test_accuracy: number | null;
  train_size: number;
  test_size: number;
  total_offers: number;
  acceptance_base_rate?: number;
  note: string;
}

export interface AppState {
  impact: ImpactSummary;
  notifications: NotificationItem[];
  ngos: NgoRecord[];
  volunteers: VolunteerProfile[];
  donors: Array<[string, string]>;
  activeListings: ActiveListing[];
  meals30Days: DailyMealsPoint[];
  modelInfo: ModelInfo;
  forecast: ForecastResponse;
}

export interface RankingResponse {
  ranked_ngos: RankedNgo[];
  why_summary: string;
  model_metrics: {
    trained: boolean;
    train_accuracy: number | null;
    test_accuracy: number | null;
    total_offers: number;
  };
}

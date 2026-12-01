/**
 * In-memory relational store, safety checks, matching, escalation, and impact logic
 * faithfully migrated from db.py for AI Studio's Node.js runtime.
 */

import type {
  DailyMealsPoint,
  ImpactSummary,
  ListingRecord,
  ListingStatus,
  NgoRecord,
  NgoStat,
  NotificationItem,
  OfferHistoryRow,
  OfferRecord,
  OfferStatus,
  OfferWithNgo,
  RankedNgo,
  VolunteerProfile,
  WeekdayAverage,
} from './types.ts';

export const KG_PER_MEAL = 0.4;
export const CO2E_KG_PER_KG_FOOD = 2.5;

export const WEEKDAYS = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
] as const;

export const MYSURU_VOLUNTEERS: VolunteerProfile[] = [
  { name: 'Kiran Kumar', vehicle: 'Two-Wheeler Crate', area: 'Vijayanagar / Gokulam' },
  { name: 'Meena Rao', vehicle: 'Hatchback Car', area: 'Nazarbad / Siddhartha Nagar' },
  { name: 'Arjun Gowda', vehicle: 'Mini Van', area: 'Hebbal / Bannimantap' },
];

const MONTHS_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export function getWeekdayName(date: Date): string {
  // JS getDay(): 0 = Sunday, 1 = Monday ... 6 = Saturday
  const jsDay = date.getDay();
  return WEEKDAYS[(jsDay + 6) % 7];
}

export function toLocalIsoSeconds(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  );
}

export function toLocalDateKey(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

export function extractDateKey(isoStr: string): string {
  return isoStr.slice(0, 10);
}

export function extractHour(isoStr: string): number {
  const dt = new Date(isoStr);
  return Number.isNaN(dt.getTime()) ? 12 : dt.getHours();
}

function formatShortTimestamp(isoStr: string): string {
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return isoStr;
  const day = String(dt.getDate()).padStart(2, '0');
  const mon = MONTHS_SHORT[dt.getMonth()];
  const hh = String(dt.getHours()).padStart(2, '0');
  const mm = String(dt.getMinutes()).padStart(2, '0');
  return `${day} ${mon}, ${hh}:${mm}`;
}

function roundTo(value: number, decimals: number): number {
  const factor = Math.pow(10, decimals);
  return Math.round(value * factor) / factor;
}

class InMemoryStore {
  ngos: NgoRecord[] = [];
  listings: ListingRecord[] = [];
  offers: OfferRecord[] = [];
  nextNgoId = 1;
  nextListingId = 1;
  nextOfferId = 1;

  reset(): void {
    this.ngos = [];
    this.listings = [];
    this.offers = [];
    this.nextNgoId = 1;
    this.nextListingId = 1;
    this.nextOfferId = 1;
  }
}

export const store = new InMemoryStore();

export function initDb(reset = false): void {
  if (reset) {
    store.reset();
  }
}

export function addNgo(params: {
  name: string;
  distance_km: number;
  capacity: number;
  has_vehicle?: boolean;
  location?: string;
  is_verified?: boolean;
}): number {
  const existing = store.ngos.find((n) => n.name === params.name);
  if (existing) {
    existing.distance_km = Number(params.distance_km);
    existing.capacity = Math.trunc(params.capacity);
    existing.has_vehicle = params.has_vehicle ?? true;
    existing.location = params.location ?? 'Mysuru';
    existing.is_verified = params.is_verified ?? true;
    return existing.id;
  }

  const record: NgoRecord = {
    id: store.nextNgoId++,
    name: params.name,
    distance_km: Number(params.distance_km),
    capacity: Math.trunc(params.capacity),
    has_vehicle: params.has_vehicle ?? true,
    location: params.location ?? 'Mysuru',
    is_verified: params.is_verified ?? true,
  };
  store.ngos.push(record);
  return record.id;
}

export function getNgos(options?: { verifiedOnly?: boolean; minCapacity?: number }): NgoRecord[] {
  const verifiedOnly = options?.verifiedOnly ?? true;
  const minCapacity = options?.minCapacity ?? 0;

  return store.ngos
    .filter((n) => n.capacity >= minCapacity && (!verifiedOnly || n.is_verified))
    .sort((a, b) => a.distance_km - b.distance_km || a.id - b.id)
    .map((n) => ({ ...n }));
}

export function setNgoVerified(ngoId: number, isVerified: boolean): void {
  const ngo = store.ngos.find((n) => n.id === ngoId);
  if (ngo) {
    ngo.is_verified = Boolean(isVerified);
  }
}

export function isListingSafe(
  cookedAt: Date | string,
  safeUntil: Date | string,
  now?: Date,
): { safe: boolean; reason: string } {
  const current = now ?? new Date();
  const cookedDt = typeof cookedAt === 'string' ? new Date(cookedAt) : cookedAt;
  const safeDt = typeof safeUntil === 'string' ? new Date(safeUntil) : safeUntil;

  if (safeDt.getTime() <= cookedDt.getTime()) {
    return { safe: false, reason: 'Refused: safe-until time must be later than cooked time.' };
  }
  if (safeDt.getTime() <= current.getTime()) {
    return {
      safe: false,
      reason: 'Refused: food has passed its safe-until window and cannot be circulated.',
    };
  }
  const remainingMinutes = (safeDt.getTime() - current.getTime()) / 60000;
  if (remainingMinutes < 15.0) {
    return {
      safe: false,
      reason: 'Refused: less than 15 minutes remaining before safe-until expiry.',
    };
  }
  return {
    safe: true,
    reason: `Safe to distribute (${Math.round(remainingMinutes)} min remaining).`,
  };
}

export function insertRawListing(params: Omit<ListingRecord, 'id'>): number {
  const record: ListingRecord = {
    id: store.nextListingId++,
    ...params,
  };
  store.listings.push(record);
  return record.id;
}

export function insertRawOffer(params: Omit<OfferRecord, 'id'>): number {
  const record: OfferRecord = {
    id: store.nextOfferId++,
    ...params,
  };
  store.offers.push(record);
  return record.id;
}

export function updateListingStatus(listingId: number, status: ListingStatus): void {
  const listing = store.listings.find((l) => l.id === listingId);
  if (listing) {
    listing.status = status;
  }
}

export function createListing(params: {
  donor_name: string;
  location: string;
  food_item: string;
  quantity: number;
  is_veg: boolean;
  weekday?: string;
  cooked_at?: Date | string;
  safe_hours?: number;
  now?: Date;
}): {
  listing_id: number;
  accepted: boolean;
  status: ListingStatus;
  reason: string;
  weekday: string;
  safe_until: string;
  cooked_at: string;
} {
  if (params.quantity <= 0) {
    throw new Error('Surplus listing quantity must be greater than zero.');
  }

  const current = params.now ?? new Date();
  const cookedDt =
    typeof params.cooked_at === 'string'
      ? new Date(params.cooked_at)
      : params.cooked_at ?? current;
  const safeHours = params.safe_hours ?? 4.0;
  const safeDt = new Date(cookedDt.getTime() + safeHours * 3600 * 1000);
  const resolvedWeekday = params.weekday ?? getWeekdayName(cookedDt);

  const { safe, reason } = isListingSafe(cookedDt, safeDt, current);
  const status: ListingStatus = safe ? 'open' : 'refused';

  const cookedIso = toLocalIsoSeconds(cookedDt);
  const safeIso = toLocalIsoSeconds(safeDt);

  const listingId = insertRawListing({
    donor_name: params.donor_name,
    location: params.location,
    food_item: params.food_item,
    quantity: Math.trunc(params.quantity),
    is_veg: Boolean(params.is_veg),
    weekday: resolvedWeekday,
    cooked_at: cookedIso,
    safe_until: safeIso,
    status,
  });

  return {
    listing_id: listingId,
    accepted: safe,
    status,
    reason,
    weekday: resolvedWeekday,
    safe_until: safeIso,
    cooked_at: cookedIso,
  };
}

export function getListings(options?: {
  status?: ListingStatus;
  includeZeroSurplus?: boolean;
}): ListingRecord[] {
  const status = options?.status;
  const includeZero = options?.includeZeroSurplus ?? false;

  return store.listings
    .filter((l) => {
      if (status !== undefined) return l.status === status;
      if (!includeZero && l.status === 'zero_surplus') return false;
      return true;
    })
    .sort((a, b) => b.cooked_at.localeCompare(a.cooked_at) || b.id - a.id)
    .map((l) => ({ ...l }));
}

export function getOffersForListing(listingId: number): OfferWithNgo[] {
  const ngoMap = new Map(store.ngos.map((n) => [n.id, n]));
  return store.offers
    .filter((o) => o.listing_id === listingId)
    .sort((a, b) => b.id - a.id)
    .map((o) => {
      const ngo = ngoMap.get(o.ngo_id);
      return {
        ...o,
        ngo_name: ngo?.name ?? `NGO #${o.ngo_id}`,
        has_vehicle: ngo?.has_vehicle ?? true,
      };
    });
}

export function getOfferHistory(): OfferHistoryRow[] {
  const ngoMap = new Map(store.ngos.map((n) => [n.id, n]));
  const listingMap = new Map(store.listings.map((l) => [l.id, l]));

  return [...store.offers]
    .sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id)
    .map((o) => {
      const ngo = ngoMap.get(o.ngo_id);
      const listing = listingMap.get(o.listing_id);
      if (!ngo || !listing) return null;
      return {
        offer_id: o.id,
        listing_id: o.listing_id,
        ngo_id: o.ngo_id,
        ngo_name: ngo.name,
        distance_km: ngo.distance_km,
        capacity: ngo.capacity,
        has_vehicle: ngo.has_vehicle,
        is_verified: ngo.is_verified,
        donor_name: listing.donor_name,
        donor_location: listing.location,
        food_item: listing.food_item,
        quantity: listing.quantity,
        is_veg: listing.is_veg,
        weekday: listing.weekday,
        cooked_at: listing.cooked_at,
        safe_until: listing.safe_until,
        listing_status: listing.status,
        offer_status: o.status,
        reply_minutes: o.reply_minutes,
        escalated_rank: o.escalated_rank,
        created_at: o.created_at,
        hour_of_day: extractHour(listing.cooked_at),
        accepted: o.status === 'accepted' ? 1 : 0,
      };
    })
    .filter((item): item is OfferHistoryRow => item !== null);
}

export function getNgoStats(): NgoStat[] {
  const decidedStatuses = new Set<OfferStatus>(['accepted', 'declined', 'ignored', 'expired']);
  const ignoredStatuses = new Set<OfferStatus>(['declined', 'ignored', 'expired']);

  const ngosSorted = [...store.ngos].sort((a, b) => a.distance_km - b.distance_km || a.id - b.id);

  return ngosSorted.map((ngo) => {
    const ngoOffers = store.offers.filter((o) => o.ngo_id === ngo.id);
    const totalDecided = ngoOffers.filter((o) => decidedStatuses.has(o.status)).length;
    const acceptedCount = ngoOffers.filter((o) => o.status === 'accepted').length;
    const ignoredCount = ngoOffers.filter((o) => ignoredStatuses.has(o.status)).length;

    const replies = ngoOffers
      .map((o) => o.reply_minutes)
      .filter((r): r is number => r !== null && Number.isFinite(r));
    const avgReply =
      replies.length > 0 ? replies.reduce((sum, v) => sum + v, 0) / replies.length : 8.0;

    const smoothedAcceptance = (acceptedCount + 1.0) / (totalDecided + 2.0);
    const rawAcceptance = totalDecided > 0 ? acceptedCount / totalDecided : 0.5;

    return {
      ngo_id: ngo.id,
      name: ngo.name,
      distance_km: ngo.distance_km,
      capacity: ngo.capacity,
      has_vehicle: ngo.has_vehicle,
      location: ngo.location,
      is_verified: ngo.is_verified,
      total_decided: totalDecided,
      accepted_count: acceptedCount,
      ignored_count: ignoredCount,
      raw_acceptance_rate: roundTo(rawAcceptance, 4),
      smoothed_acceptance_rate: roundTo(smoothedAcceptance, 4),
      avg_reply_minutes: roundTo(avgReply, 2),
    };
  });
}

export function rankNgosForListing(params: {
  quantity: number;
  excludeNgoIds?: Set<number>;
  requireVerified?: boolean;
}): RankedNgo[] {
  const excluded = params.excludeNgoIds ?? new Set<number>();
  const requireVerified = params.requireVerified ?? true;
  const stats = getNgoStats();
  const ranked: RankedNgo[] = [];

  for (const ngo of stats) {
    if (excluded.has(ngo.ngo_id)) continue;
    if (requireVerified && !ngo.is_verified) continue;
    if (ngo.capacity < params.quantity) continue;

    const acc = ngo.smoothed_acceptance_rate;
    const waitMin = ngo.avg_reply_minutes;
    const dist = ngo.distance_km;
    const vehicleBonus = ngo.has_vehicle ? 0.05 : -0.05;

    const waitingPenalty = (waitMin / 15.0) * 0.25;
    const distancePenalty = (dist / 10.0) * 0.15;
    const score = acc + vehicleBonus - waitingPenalty - distancePenalty;

    const vehicleLabel = ngo.has_vehicle ? 'Has vehicle' : 'Needs volunteer transport';
    const vehicleNote = ngo.has_vehicle ? 'has pickup vehicle' : 'needs volunteer driver';
    const explanation =
      `${ngo.name} (${dist.toFixed(1)} km): ${Math.round(acc * 100)}% smoothed acceptance ` +
      `(${ngo.accepted_count}/${ngo.total_decided} offers), ` +
      `avg reply ${waitMin.toFixed(1)} min, ${vehicleNote}.`;

    ranked.push({
      ...ngo,
      score: roundTo(score, 4),
      predicted_acceptance_pct: roundTo(acc * 100.0, 1),
      smoothed_wait_minutes: roundTo(waitMin, 1),
      vehicle_label: vehicleLabel,
      explanation,
    });
  }

  ranked.sort((a, b) => b.score - a.score || a.distance_km - b.distance_km || a.ngo_id - b.ngo_id);
  return ranked;
}

export function createPriorityOffer(params: {
  listing_id: number;
  ngo_id?: number;
  created_at?: Date | string;
}): {
  created: boolean;
  reason?: string;
  offer_id?: number;
  listing_id?: number;
  ngo_id?: number;
  ngo_name?: string;
  escalated_rank?: number;
  status?: OfferStatus;
} {
  const timestamp =
    typeof params.created_at === 'string'
      ? params.created_at
      : toLocalIsoSeconds(params.created_at ?? new Date());

  const listing = store.listings.find((l) => l.id === params.listing_id);
  if (!listing) {
    throw new Error(`Listing ${params.listing_id} not found.`);
  }
  if (listing.status !== 'open') {
    throw new Error(`Listing ${params.listing_id} is '${listing.status}' and cannot receive offers.`);
  }

  const existingOffers = store.offers.filter((o) => o.listing_id === params.listing_id);
  const askedIds = new Set(existingOffers.map((o) => o.ngo_id));
  const maxRank = existingOffers.reduce((max, o) => Math.max(max, o.escalated_rank), 0);
  const nextRank = maxRank + 1;

  let targetNgoId: number;
  let targetNgoName: string;

  if (params.ngo_id === undefined) {
    const candidates = rankNgosForListing({
      quantity: listing.quantity,
      excludeNgoIds: askedIds,
    });
    if (candidates.length === 0) {
      return { created: false, reason: 'No remaining eligible NGOs with sufficient capacity.' };
    }
    targetNgoId = candidates[0].ngo_id;
    targetNgoName = candidates[0].name;
  } else {
    const ngo = store.ngos.find((n) => n.id === params.ngo_id);
    if (!ngo) {
      throw new Error(`NGO ${params.ngo_id} not found.`);
    }
    targetNgoId = ngo.id;
    targetNgoName = ngo.name;
  }

  const offerId = insertRawOffer({
    listing_id: params.listing_id,
    ngo_id: targetNgoId,
    status: 'pending',
    reply_minutes: null,
    escalated_rank: nextRank,
    created_at: timestamp,
  });

  return {
    created: true,
    offer_id: offerId,
    listing_id: params.listing_id,
    ngo_id: targetNgoId,
    ngo_name: targetNgoName,
    escalated_rank: nextRank,
    status: 'pending',
  };
}

export function respondToOffer(params: {
  offer_id: number;
  accepted: boolean;
  reply_minutes?: number;
  outcome?: 'accepted' | 'declined' | 'ignored';
}): {
  offer_id: number;
  listing_id: number;
  ngo_id: number;
  offer_status: OfferStatus;
  listing_status: ListingStatus;
  reply_minutes: number;
} {
  const offer = store.offers.find((o) => o.id === params.offer_id);
  if (!offer) {
    throw new Error(`Offer ${params.offer_id} not found.`);
  }

  const replyMinutes = params.reply_minutes ?? 5.0;
  const newOfferStatus: OfferStatus =
    params.outcome ?? (params.accepted ? 'accepted' : 'ignored');
  const isAccepted = newOfferStatus === 'accepted';

  offer.status = newOfferStatus;
  offer.reply_minutes = replyMinutes;

  let listingStatus: ListingStatus = 'open';
  if (isAccepted) {
    updateListingStatus(offer.listing_id, 'claimed');
    for (const other of store.offers) {
      if (other.listing_id === offer.listing_id && other.id !== offer.id && other.status === 'pending') {
        other.status = 'expired';
      }
    }
    listingStatus = 'claimed';
  }

  return {
    offer_id: offer.id,
    listing_id: offer.listing_id,
    ngo_id: offer.ngo_id,
    offer_status: newOfferStatus,
    listing_status: listingStatus,
    reply_minutes: replyMinutes,
  };
}

export function escalateOffer(params: {
  listing_id: number;
  timeout_minutes?: number;
  now?: Date;
}): {
  escalated: boolean;
  listing_status?: ListingStatus;
  reason?: string;
  offer_id?: number;
  ngo_id?: number;
  ngo_name?: string;
  escalated_rank?: number;
} {
  const current = params.now ?? new Date();
  const timeoutMinutes = params.timeout_minutes ?? 15.0;

  const listing = store.listings.find((l) => l.id === params.listing_id);
  if (!listing) {
    throw new Error(`Listing ${params.listing_id} not found.`);
  }

  const { safe, reason } = isListingSafe(listing.cooked_at, listing.safe_until, current);
  if (!safe) {
    listing.status = 'expired';
    for (const o of store.offers) {
      if (o.listing_id === params.listing_id && o.status === 'pending') {
        o.status = 'expired';
      }
    }
    return { escalated: false, listing_status: 'expired', reason };
  }

  const pendingOffers = store.offers
    .filter((o) => o.listing_id === params.listing_id && o.status === 'pending')
    .sort((a, b) => b.id - a.id);

  if (pendingOffers.length > 0) {
    pendingOffers[0].status = 'ignored';
    pendingOffers[0].reply_minutes = timeoutMinutes;
  }

  const nextOffer = createPriorityOffer({
    listing_id: params.listing_id,
    created_at: current,
  });

  if (!nextOffer.created) {
    return {
      escalated: false,
      listing_status: 'open',
      reason: nextOffer.reason ?? 'No further NGOs available.',
    };
  }

  return {
    escalated: true,
    offer_id: nextOffer.offer_id,
    ngo_id: nextOffer.ngo_id,
    ngo_name: nextOffer.ngo_name,
    escalated_rank: nextOffer.escalated_rank,
  };
}

export function markDelivered(listingId: number): void {
  updateListingStatus(listingId, 'delivered');
}

export function expireStaleListings(now?: Date): number {
  const currentIso = toLocalIsoSeconds(now ?? new Date());
  const staleIds: number[] = [];

  for (const l of store.listings) {
    if (l.status === 'open' && l.safe_until <= currentIso) {
      l.status = 'expired';
      staleIds.push(l.id);
    }
  }

  if (staleIds.length === 0) return 0;

  const staleSet = new Set(staleIds);
  for (const o of store.offers) {
    if (o.status === 'pending' && staleSet.has(o.listing_id)) {
      o.status = 'expired';
    }
  }
  return staleIds.length;
}

export function getWeekdaySurplusAverage(weekday: string): WeekdayAverage {
  if (!(WEEKDAYS as readonly string[]).includes(weekday)) {
    throw new Error(`Invalid weekday '${weekday}'.`);
  }

  const dayTotalsMap = new Map<string, number>();
  for (const l of store.listings) {
    if (l.weekday === weekday && l.status !== 'refused') {
      const dateKey = extractDateKey(l.cooked_at);
      dayTotalsMap.set(dateKey, (dayTotalsMap.get(dateKey) ?? 0) + l.quantity);
    }
  }

  const dayTotals = Array.from(dayTotalsMap.values());
  if (dayTotals.length === 0) {
    return {
      weekday,
      total_days: 0,
      zero_surplus_days: 0,
      total_meals: 0,
      avg_meals: 0.0,
    };
  }

  const totalDays = dayTotals.length;
  const zeroDays = dayTotals.filter((v) => v === 0).length;
  const totalMeals = dayTotals.reduce((sum, v) => sum + v, 0);

  return {
    weekday,
    total_days: totalDays,
    zero_surplus_days: zeroDays,
    total_meals: totalMeals,
    avg_meals: roundTo(totalMeals / totalDays, 2),
  };
}

export function getImpactSummary(): ImpactSummary {
  const deliveredListings = store.listings.filter(
    (l) => l.status === 'claimed' || l.status === 'delivered',
  );
  const deliveries = deliveredListings.length;
  const mealsDelivered = deliveredListings.reduce((sum, l) => sum + l.quantity, 0);
  const foodRescuedKg = roundTo(mealsDelivered * KG_PER_MEAL, 2);
  const co2eAvoidedKg = roundTo(foodRescuedKg * CO2E_KG_PER_KG_FOOD, 2);

  return {
    deliveries,
    meals_delivered: mealsDelivered,
    food_rescued_kg: foodRescuedKg,
    co2e_avoided_kg: co2eAvoidedKg,
  };
}

export function getLast30DaysMeals(days = 30, referenceDate?: Date): DailyMealsPoint[] {
  const ref = referenceDate ?? new Date();
  const endDay = new Date(ref.getFullYear(), ref.getMonth(), ref.getDate());
  const startDay = new Date(endDay.getTime() - (days - 1) * 86400 * 1000);
  const startIso = toLocalDateKey(startDay);
  const endIso = toLocalDateKey(endDay);

  const mealsByDay = new Map<string, number>();
  for (const l of store.listings) {
    if (l.status !== 'claimed' && l.status !== 'delivered') continue;
    const dayKey = extractDateKey(l.cooked_at);
    if (dayKey >= startIso && dayKey <= endIso) {
      mealsByDay.set(dayKey, (mealsByDay.get(dayKey) ?? 0) + l.quantity);
    }
  }

  const timeline: DailyMealsPoint[] = [];
  for (let offset = 0; offset < days; offset++) {
    const day = new Date(startDay.getTime() + offset * 86400 * 1000);
    const iso = toLocalDateKey(day);
    timeline.push({ date: iso, meals_delivered: mealsByDay.get(iso) ?? 0 });
  }
  return timeline;
}

export function getRecentNotifications(limit = 8): NotificationItem[] {
  const ngoMap = new Map(store.ngos.map((n) => [n.id, n]));
  const listingMap = new Map(store.listings.map((l) => [l.id, l]));

  const refusedRows = store.listings
    .filter((l) => l.status === 'refused')
    .sort((a, b) => b.id - a.id)
    .slice(0, 3);

  const offerRows = [...store.offers]
    .sort((a, b) => b.id - a.id)
    .slice(0, limit);

  const events: NotificationItem[] = [];

  for (const r of refusedRows) {
    events.push({
      timestamp: formatShortTimestamp(r.cooked_at),
      kind: 'warning',
      text: `Safety check refused '${r.food_item}' (${r.quantity} meals) from ${r.donor_name}.`,
    });
  }

  for (const o of offerRows) {
    const ngo = ngoMap.get(o.ngo_id);
    const listing = listingMap.get(o.listing_id);
    if (!ngo || !listing) continue;

    const dt = formatShortTimestamp(o.created_at);
    const food = listing.food_item;
    const qty = listing.quantity;
    const ngoName = ngo.name;
    const ostatus = o.status;
    const lstatus = listing.status;

    let msg: string;
    let kind: 'success' | 'warning' | 'info';

    if (ostatus === 'accepted' && lstatus === 'delivered') {
      msg = `'${food}' reached people in need via ${ngoName} (${qty} meals).`;
      kind = 'success';
    } else if (ostatus === 'accepted') {
      const replyMin = Math.round(o.reply_minutes ?? 5);
      msg = `${ngoName} claimed '${food}' (${qty} meals) in ${replyMin} min.`;
      kind = 'success';
    } else if (ostatus === 'pending') {
      msg = `Priority Offer #${o.escalated_rank}: waiting on ${ngoName} for '${food}' (${qty} meals).`;
      kind = 'info';
    } else if (ostatus === 'declined') {
      msg = `${ngoName} declined '${food}' — moved to next-best NGO.`;
      kind = 'warning';
    } else if (ostatus === 'ignored') {
      msg = `No reply from ${ngoName} in 15 min for '${food}' — auto-escalated.`;
      kind = 'warning';
    } else {
      msg = `Offer to ${ngoName} for '${food}' expired.`;
      kind = 'warning';
    }

    events.push({ timestamp: dt, kind, text: msg });
  }

  return events.slice(0, limit);
}

export function getAllDailySurplusRows(): Array<{
  day_date: string;
  weekday: string;
  actual_meals: number;
}> {
  const byDay = new Map<string, { day_date: string; weekday: string; actual_meals: number }>();

  for (const l of store.listings) {
    if (l.status === 'refused') continue;
    const dayDate = extractDateKey(l.cooked_at);
    const key = `${dayDate}|${l.weekday}`;
    const existing = byDay.get(key);
    if (existing) {
      existing.actual_meals += l.quantity;
    } else {
      byDay.set(key, {
        day_date: dayDate,
        weekday: l.weekday,
        actual_meals: l.quantity,
      });
    }
  }

  return Array.from(byDay.values()).sort((a, b) => b.day_date.localeCompare(a.day_date));
}

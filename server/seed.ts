/**
 * Deterministic Mysuru seed data migrated from seed.py.
 * Populates 5 Mysuru NGOs (with Hope Kitchen at 1.0 km rarely answering),
 * 6 Mysuru hotel/caterer donors, 8 weeks of weekday history including
 * zero-surplus days, and ~180 historical offers.
 */

import {
  addNgo,
  getWeekdayName,
  initDb,
  insertRawListing,
  insertRawOffer,
  toLocalIsoSeconds,
  updateListingStatus,
} from './db.ts';

export interface MysuruNgoSeed {
  name: string;
  distance_km: number;
  capacity: number;
  has_vehicle: boolean;
  location: string;
  is_verified: boolean;
  accept_prob: number;
  accept_reply_range: [number, number];
}

export const MYSURU_NGOS: MysuruNgoSeed[] = [
  {
    name: 'Hope Kitchen',
    distance_km: 1.0,
    capacity: 120,
    has_vehicle: true,
    location: 'Vijayanagar, Mysuru',
    is_verified: true,
    accept_prob: 0.12,
    accept_reply_range: [9.0, 14.0],
  },
  {
    name: 'Akshaya Patra Mysuru',
    distance_km: 2.4,
    capacity: 220,
    has_vehicle: true,
    location: 'Hebbal, Mysuru',
    is_verified: true,
    accept_prob: 0.90,
    accept_reply_range: [3.0, 7.0],
  },
  {
    name: 'Annapoorna Seva Trust',
    distance_km: 3.1,
    capacity: 150,
    has_vehicle: true,
    location: 'Gokulam, Mysuru',
    is_verified: true,
    accept_prob: 0.84,
    accept_reply_range: [4.0, 8.5],
  },
  {
    name: 'Mysuru Hunger Relief',
    distance_km: 4.2,
    capacity: 110,
    has_vehicle: true,
    location: 'Kuvempunagar, Mysuru',
    is_verified: true,
    accept_prob: 0.78,
    accept_reply_range: [5.0, 10.0],
  },
  {
    name: 'Chamundi Care Shelter',
    distance_km: 5.0,
    capacity: 90,
    has_vehicle: false,
    location: 'Nazarbad, Mysuru',
    is_verified: true,
    accept_prob: 0.72,
    accept_reply_range: [6.5, 11.5],
  },
];

export const MYSURU_DONORS: Array<[string, string]> = [
  ['Hotel Pai Vista', 'Bannimantap, Mysuru'],
  ['Lalitha Mahal Palace Kitchen', 'Siddhartha Nagar, Mysuru'],
  ['Mysuru Palace Event Caterers', 'Sayyaji Rao Road, Mysuru'],
  ['Green Leaf Veg Caterers', 'Vontikoppal, Mysuru'],
  ['Hotel Siddhartha Banquet', 'Nazarbad, Mysuru'],
  ['Ruchi Veg Darshini', 'Saraswathipuram, Mysuru'],
];

export const MYSURU_FOODS: Array<[string, boolean]> = [
  ['Vegetable Pulao & Kurma', true],
  ['Bisi Bele Bath', true],
  ['Masala Dosa Batter & Chutney', true],
  ['Idli Vada & Sambar', true],
  ['Paneer Butter Masala & Naan', true],
  ['Curd Rice & Pickle', true],
  ['Mysuru Pak & Sweets Tray', true],
  ['Chicken Biryani', false],
  ['Egg Fried Rice & Manchurian', false],
];

export class SeededRng {
  private state: number;

  constructor(seed: number) {
    this.state = seed >>> 0;
  }

  random(): number {
    // Mulberry32 deterministic PRNG
    this.state = (this.state + 0x6d2b79f5) >>> 0;
    let t = this.state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  randint(min: number, max: number): number {
    return min + Math.floor(this.random() * (max - min + 1));
  }

  uniform(min: number, max: number): number {
    return min + this.random() * (max - min);
  }

  choice<T>(items: readonly T[]): T {
    return items[Math.floor(this.random() * items.length)];
  }
}

export function seedDatabase(options?: {
  days?: number;
  reset?: boolean;
  seed?: number;
}): {
  ngos: number;
  listings: number;
  zero_surplus_days: number;
  offers: number;
} {
  const days = options?.days ?? 56;
  const reset = options?.reset ?? true;
  const seed = options?.seed ?? 42;

  const rng = new SeededRng(seed);
  initDb(reset);

  const ngoIds = new Map<string, number>();
  const ngoProfiles = new Map<string, MysuruNgoSeed>();
  for (const ngo of MYSURU_NGOS) {
    ngoProfiles.set(ngo.name, ngo);
    ngoIds.set(
      ngo.name,
      addNgo({
        name: ngo.name,
        distance_km: ngo.distance_km,
        capacity: ngo.capacity,
        has_vehicle: ngo.has_vehicle,
        location: ngo.location,
        is_verified: ngo.is_verified,
      }),
    );
  }

  const now = new Date();
  const endDay = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 12, 0, 0, 0);
  const startDay = new Date(endDay.getTime() - (days - 1) * 86400 * 1000);

  let listingsCount = 0;
  let offersCount = 0;
  let zeroSurplusCount = 0;

  for (let offset = 0; offset < days; offset++) {
    const dayDt = new Date(startDay.getTime() + offset * 86400 * 1000);
    const weekday = getWeekdayName(dayDt);
    const isWeekend = weekday === 'Friday' || weekday === 'Saturday' || weekday === 'Sunday';

    const zeroProb = isWeekend ? 0.10 : 0.30;
    if (rng.random() < zeroProb) {
      const cookedDt = new Date(dayDt.getFullYear(), dayDt.getMonth(), dayDt.getDate(), 21, 0, 0);
      const safeDt = new Date(cookedDt.getTime() + 4 * 3600 * 1000);
      insertRawListing({
        donor_name: 'Mysuru Daily Summary',
        location: 'Mysuru',
        food_item: 'No surplus',
        quantity: 0,
        is_veg: true,
        weekday,
        cooked_at: toLocalIsoSeconds(cookedDt),
        safe_until: toLocalIsoSeconds(safeDt),
        status: 'zero_surplus',
      });
      listingsCount++;
      zeroSurplusCount++;
      continue;
    }

    const dailyEvents = isWeekend || rng.random() < 0.45 ? 2 : 1;
    for (let eventIdx = 0; eventIdx < dailyEvents; eventIdx++) {
      const [donorName, donorLoc] = rng.choice(MYSURU_DONORS);
      let [foodItem, isVeg] = rng.choice(MYSURU_FOODS);
      if (donorName.includes('Veg') && !isVeg) {
        foodItem = 'Bisi Bele Bath';
        isVeg = true;
      }

      const hour = eventIdx === 0 ? rng.choice([14, 15, 20, 21, 22]) : rng.choice([21, 22]);
      const minute = rng.choice([0, 15, 30, 45]);
      const cookedDt = new Date(dayDt.getFullYear(), dayDt.getMonth(), dayDt.getDate(), hour, minute, 0);
      const safeHours = rng.choice([3.5, 4.0, 5.0]);
      const safeDt = new Date(cookedDt.getTime() + safeHours * 3600 * 1000);

      const baseQty = isWeekend ? rng.randint(45, 95) : rng.randint(25, 65);
      const listingId = insertRawListing({
        donor_name: donorName,
        location: donorLoc,
        food_item: foodItem,
        quantity: baseQty,
        is_veg: isVeg,
        weekday,
        cooked_at: toLocalIsoSeconds(cookedDt),
        safe_until: toLocalIsoSeconds(safeDt),
        status: 'open',
      });
      listingsCount++;

      let eligible = MYSURU_NGOS.filter((n) => n.capacity >= baseQty).sort(
        (a, b) => a.distance_km - b.distance_km,
      );

      if (rng.random() < 0.35 && eligible.length > 1) {
        const first = eligible[0];
        const rest = eligible.slice(1);
        const shift = rng.randint(1, rest.length);
        eligible = [...rest.slice(shift - 1), first, ...rest.slice(0, shift - 1)];
      }

      let claimed = false;
      let offerTime = new Date(cookedDt.getTime() + 2 * 60 * 1000);

      for (let i = 0; i < Math.min(3, eligible.length); i++) {
        const ngo = eligible[i];
        const rank = i + 1;
        const profile = ngoProfiles.get(ngo.name)!;

        let effProb = profile.accept_prob;
        if (hour >= 22 && !profile.has_vehicle) {
          effProb -= 0.15;
        }

        const accepted = rng.random() < effProb;
        if (accepted) {
          const replyMin = Math.round(rng.uniform(...profile.accept_reply_range) * 10) / 10;
          insertRawOffer({
            listing_id: listingId,
            ngo_id: ngoIds.get(ngo.name)!,
            status: 'accepted',
            reply_minutes: replyMin,
            escalated_rank: rank,
            created_at: toLocalIsoSeconds(offerTime),
          });
          updateListingStatus(listingId, 'delivered');
          offersCount++;
          claimed = true;
          break;
        } else {
          insertRawOffer({
            listing_id: listingId,
            ngo_id: ngoIds.get(ngo.name)!,
            status: 'ignored',
            reply_minutes: 15.0,
            escalated_rank: rank,
            created_at: toLocalIsoSeconds(offerTime),
          });
          offersCount++;
          offerTime = new Date(offerTime.getTime() + 15 * 60 * 1000);
        }
      }

      if (!claimed) {
        updateListingStatus(listingId, 'expired');
      }
    }
  }

  return {
    ngos: MYSURU_NGOS.length,
    listings: listingsCount,
    zero_surplus_days: zeroSurplusCount,
    offers: offersCount,
  };
}

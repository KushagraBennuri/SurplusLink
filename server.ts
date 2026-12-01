/**
 * Express + Vite full-stack server for SurplusLink Mysuru on port 3000 (0.0.0.0).
 */

import express from 'express';
import path from 'path';
import { fileURLToPath } from 'url';

import {
  createListing,
  createPriorityOffer,
  escalateOffer,
  expireStaleListings,
  getImpactSummary,
  getLast30DaysMeals,
  getListings,
  getNgos,
  getOffersForListing,
  getRecentNotifications,
  markDelivered,
  MYSURU_VOLUNTEERS,
  respondToOffer,
  setNgoVerified,
} from './server/db.ts';
import { parseSurplusIntake } from './server/intakeAi.ts';
import { rankNgosWithMl, trainAcceptanceModel } from './server/mlEngine.ts';
import { MYSURU_DONORS, seedDatabase } from './server/seed.ts';
import { forecastTomorrowAndBacktest, run400ListingSimulation } from './server/simulation.ts';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

// Auto-seed deterministic Mysuru demo data on server startup
seedDatabase({ reset: true });
expireStaleListings();

function buildAppState() {
  expireStaleListings();

  const openListings = getListings({ status: 'open' });
  const claimedListings = getListings({ status: 'claimed' });
  const nowMs = Date.now();

  const activeListings = [...openListings, ...claimedListings].map((listing) => {
    const safeMs = new Date(listing.safe_until).getTime();
    const minsLeft = Math.max(0, Math.floor((safeMs - nowMs) / 60000));
    const offers = getOffersForListing(listing.id);
    return {
      ...listing,
      mins_left: minsLeft,
      offers,
    };
  });

  const modelBundle = trainAcceptanceModel();
  const { model: _omitModel, ...modelInfo } = modelBundle;

  return {
    impact: getImpactSummary(),
    notifications: getRecentNotifications(6),
    ngos: getNgos({ verifiedOnly: false }),
    volunteers: MYSURU_VOLUNTEERS,
    donors: MYSURU_DONORS,
    activeListings,
    meals30Days: getLast30DaysMeals(30),
    modelInfo,
    forecast: forecastTomorrowAndBacktest(),
  };
}

async function startServer() {
  const app = express();
  app.use(express.json({ limit: '10mb' }));

  app.get('/api/state', (_req, res) => {
    res.json(buildAppState());
  });

  app.post('/api/reset', (_req, res) => {
    seedDatabase({ reset: true });
    res.json({
      message: 'Fresh Mysuru demo dataset restored!',
      state: buildAppState(),
    });
  });

  app.post('/api/ngos/:id/verify', (req, res) => {
    const ngoId = Number(req.params.id);
    const isVerified = Boolean(req.body?.is_verified);
    if (!Number.isInteger(ngoId)) {
      return res.status(400).json({ error: 'Invalid NGO ID.' });
    }
    setNgoVerified(ngoId, isVerified);
    return res.json({ state: buildAppState() });
  });

  app.post('/api/intake/parse', async (req, res) => {
    try {
      const text = typeof req.body?.text === 'string' ? req.body.text : '';
      const imageBase64 = typeof req.body?.imageBase64 === 'string' ? req.body.imageBase64 : undefined;
      const imageMime = typeof req.body?.imageMime === 'string' ? req.body.imageMime : 'image/jpeg';

      const parsed = await parseSurplusIntake({ text, imageBase64, imageMime });
      return res.json(parsed);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to parse surplus intake.';
      return res.status(500).json({
        ok: false,
        food_name: '',
        is_veg: true,
        quantity: 40,
        safe_hours: 4.0,
        source: 'manual_fallback',
        message: msg,
      });
    }
  });

  app.post('/api/listings', (req, res) => {
    try {
      const donorName = String(req.body?.donor_name ?? 'Other Mysuru Kitchen').trim() || 'Other Mysuru Kitchen';
      const location = String(req.body?.location ?? 'Mysuru').trim() || 'Mysuru';
      const foodItem = String(req.body?.food_item ?? '').trim() || 'Cooked Surplus Meal';
      const quantity = Number(req.body?.quantity ?? 40);
      const isVeg = Boolean(req.body?.is_veg ?? true);
      const hoursSinceCooked = Math.max(0, Number(req.body?.hours_since_cooked ?? 0));
      const safeHours = Number(req.body?.safe_hours ?? 4.0);

      if (!Number.isFinite(quantity) || quantity < 1 || quantity > 500) {
        return res.status(400).json({ accepted: false, reason: 'Quantity must be between 1 and 500 meals.' });
      }

      const now = new Date();
      const cookedAt = new Date(now.getTime() - hoursSinceCooked * 3600 * 1000);

      const created = createListing({
        donor_name: donorName,
        location,
        food_item: foodItem,
        quantity: Math.trunc(quantity),
        is_veg: isVeg,
        cooked_at: cookedAt,
        safe_hours: safeHours,
        now,
      });

      if (!created.accepted) {
        return res.json({
          accepted: false,
          reason: created.reason,
          listing_id: created.listing_id,
          state: buildAppState(),
        });
      }

      const ranking = rankNgosWithMl({
        quantity: Math.trunc(quantity),
        weekday: created.weekday,
        hourOfDay: cookedAt.getHours(),
      }).ranked_ngos;

      if (ranking.length === 0) {
        return res.json({
          accepted: true,
          warning: true,
          listing_id: created.listing_id,
          message: `Listing #${created.listing_id} posted, but no verified NGO currently has capacity for ${Math.trunc(quantity)} meals.`,
          state: buildAppState(),
        });
      }

      const offer = createPriorityOffer({
        listing_id: created.listing_id,
        ngo_id: ranking[0].ngo_id,
        created_at: now,
      });

      return res.json({
        accepted: true,
        listing_id: created.listing_id,
        offer,
        message: `Listing #${created.listing_id} posted! Priority Offer #1 dispatched to **${offer.ngo_name}**. Open Tab 2 to watch live matching & escalation.`,
        state: buildAppState(),
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to create listing.';
      return res.status(400).json({ accepted: false, reason: msg });
    }
  });

  app.post('/api/listings/test-expired', (_req, res) => {
    const now = new Date();
    const cookedAt = new Date(now.getTime() - 6 * 3600 * 1000);
    const expiredRes = createListing({
      donor_name: 'Hotel Siddhartha Banquet',
      location: 'Nazarbad, Mysuru',
      food_item: 'Curd Rice (Cooked 6h ago)',
      quantity: 35,
      is_veg: true,
      cooked_at: cookedAt,
      safe_hours: 4.0,
      now,
    });
    return res.json({
      accepted: expiredRes.accepted,
      reason: expiredRes.reason,
      state: buildAppState(),
    });
  });

  app.get('/api/rankings', (req, res) => {
    const quantity = Math.max(1, Number(req.query.quantity ?? 50));
    const weekday = typeof req.query.weekday === 'string' && req.query.weekday ? req.query.weekday : null;
    const hourParam = req.query.hour !== undefined ? Number(req.query.hour) : null;
    const hourOfDay = hourParam !== null && Number.isFinite(hourParam) ? hourParam : null;

    const result = rankNgosWithMl({
      quantity,
      weekday,
      hourOfDay,
    });
    return res.json(result);
  });

  app.post('/api/offers/:id/respond', (req, res) => {
    try {
      const offerId = Number(req.params.id);
      const outcome = req.body?.outcome === 'declined' ? 'declined' : 'accepted';
      const replyMinutes = Number(req.body?.reply_minutes ?? (outcome === 'accepted' ? 4.5 : 3.5));
      const ngoName = String(req.body?.ngo_name ?? 'NGO');

      const result = respondToOffer({
        offer_id: offerId,
        accepted: outcome === 'accepted',
        reply_minutes: replyMinutes,
        outcome,
      });

      let message = `${ngoName} accepted! ML stats updated.`;
      let kind: 'success' | 'warning' = 'success';

      if (outcome === 'declined') {
        const nextEsc = createPriorityOffer({ listing_id: result.listing_id });
        kind = 'warning';
        if (nextEsc.created) {
          message = `${ngoName} declined. Escalated immediately to **${nextEsc.ngo_name}** (Rank #${nextEsc.escalated_rank}).`;
        } else {
          message = `${ngoName} declined. ${nextEsc.reason ?? 'No further NGOs available.'}`;
        }
      }

      return res.json({
        result,
        kind,
        message,
        state: buildAppState(),
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Failed to update offer.';
      return res.status(400).json({ error: msg });
    }
  });

  app.post('/api/listings/:id/escalate', (req, res) => {
    try {
      const listingId = Number(req.params.id);
      const ngoName = String(req.body?.ngo_name ?? 'Previous NGO');
      const esc = escalateOffer({
        listing_id: listingId,
        timeout_minutes: 15.0,
      });

      const message = esc.escalated
        ? `${ngoName} ignored the offer. Auto-escalated to **${esc.ngo_name}** (Rank #${esc.escalated_rank}).`
        : esc.reason ?? 'Escalation ended.';

      return res.json({
        escalated: esc.escalated,
        kind: esc.escalated ? 'warning' : 'error',
        message,
        state: buildAppState(),
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Escalation failed.';
      return res.status(400).json({ error: msg });
    }
  });

  app.post('/api/listings/:id/deliver', (req, res) => {
    const listingId = Number(req.params.id);
    const chosenDriver = String(req.body?.driver ?? 'NGO Own Vehicle');
    markDelivered(listingId);
    return res.json({
      message: `Delivery confirmed (${chosenDriver}) and logged to impact metrics!`,
      state: buildAppState(),
    });
  });

  app.post('/api/simulation', (_req, res) => {
    const results = run400ListingSimulation(400, [7, 21, 42, 84, 128]);
    return res.json(results);
  });

  const isProd = process.env.NODE_ENV === 'production';
  if (!isProd) {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  } else {
    const distDir = path.resolve(__dirname, 'dist');
    app.use(express.static(distDir));
    app.get('*', (_req, res) => {
      res.sendFile(path.join(distDir, 'index.html'));
    });
  }

  const PORT = 3000;
  app.listen(PORT, '0.0.0.0', () => {
    console.log(`SurplusLink Mysuru running on http://0.0.0.0:${PORT}`);
  });
}

startServer();

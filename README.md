# SurplusLink Mysuru — Byte Crew (Team ID: 26NGB20260)

Cooked surplus food redistribution platform for **Next Gen Buildathon (Chapter 2)**, built by **Byte Crew** as a **6-step closed-loop Intelligent System** (`Perceive → Predict → Decide → Act → Learn → Explain`), migrated to TypeScript, React, Vite, Express, Recharts, and `@google/genai` for AI Studio's Node.js runtime.

## Prototype Highlights
- **One-Tap Repeat Donation & AI Intake**: Busy kitchens can re-post common surpluses in one click, or type/upload a photo for server-side Google Gemini extraction (`gemini-4-hydrogen`, 8s timeout, with automatic offline smart fallback). Human donors always confirm safety.
- **Safe-Until Timer Gate**: Refuses expired batches or food with `<15 min` remaining before expiry.
- **ML NGO Ranking & Plain-English Explanation**: Logistic Regression + smoothed waiting penalty + distance demotes nearby unreliable **Hope Kitchen (1.0 km)** below dependable NGOs farther away.
- **15-Min Auto-Escalation, Volunteer Transport & Admin Approval**: Live Accept / Decline / Ignore buttons adapt ML rankings on the spot, dispatch Mysuru volunteer drivers when an NGO lacks a vehicle, and enforce admin NGO verification.
- **Live Notifications & 30-Day Evidence**: Sidebar notification feed, 30-day meals delivered chart, unbiased weekday forecast vs. simple overall average, and a 400-donation multi-seed simulation.

## Running Locally

```bash
npm install
npm run dev
```

The server listens on `http://0.0.0.0:3000` and auto-seeds the Mysuru demo dataset in memory on startup. Set `GEMINI_API_KEY` in environment secrets to enable live Gemini AI intake parsing (otherwise the offline smart fallback parser runs automatically).

# SurplusLink — Byte Crew (Team ID: 26NGB20260)

Cooked surplus food redistribution platform for **Next Gen Buildathon (Chapter 2)**, built by **Byte Crew** as a **6-step closed-loop Intelligent System** (`Perceive → Predict → Decide → Act → Learn → Explain`) using Python 3.12 (3.11+ compatible), SQLite, scikit-learn, pandas, Altair, Google Gemini (`google-genai`), and Streamlit.

## Prototype Highlights
- **Role-Focused Mysuru Portals (Donor, NGO & Admin)**: Switch cleanly between **Donor Portal** (kitchen overview, surplus posting, live pickup tracking, no-show reporting, penalty-free rescind, and FSSAI log), **NGO Portal** (verification gate, real incoming Priority & Broadcast offers, 30-min claimed pickup commitments, and reliability scorecard), and **Admin / Operations** (full 5-section control tower) with live **Light** (Pure White + Charcoal + Emerald) and **Dark** (Deep Slate + Steel Blue + Warm Amber) modes.
- **One-Tap Repeat Donation & Multimodal AI Intake**: Mysuru kitchens can re-post common surpluses in one click, or type/upload a photo for Google Gemini (`gemini-4-hydrogen`) extraction with an automatic offline smart fallback and mandatory human FSSAI safety attestation.
- **Safe-Until Timer Gate & Two-Stage Auto-Escalation ("Next NGO, Then All")**: Refuses expired batches, batches with `<15 min` remaining, or unattested listings. Logistic Regression + smoothed reply-time penalty + distance demotes unreliable nearby **Hope Kitchen (1.0 km)** below dependable Mysuru NGOs. Unanswered offers escalate from Priority #1 to Priority #2, then automatically broadcast to all remaining verified NGOs in range.
- **30-Minute Pickup Deadline, No-Show Auto-Reassignment & Bidirectional Rescind**: Claimed batches get a 30-minute collection deadline (capped at `safe_until`). If an NGO cancels after accepting or fails to arrive in time, their ML reliability score is penalized and the batch automatically alerts the next ranked NGO (or Broadcast Pool). Donors can rescind before physical pickup with a reason without penalizing NGOs.
- **Delivery Audit Log, Admin Verification Queue & 400-Donation Proof**: Searchable FSSAI delivery & cancellation log, live approval queue for pending Mysuru NGO registrations, Mysuru volunteer driver dispatch, 6 live Slide-8 KPIs, 30-day meals chart, zero-bias weekday forecast back-test, and 400-donation multi-seed simulation.

## Quickstart (Local — Python 3.12 / 3.11+)

```bash
pip install -r requirements.txt
python seed.py
pytest
streamlit run app.py
```

## Deploy on Streamlit Community Cloud
1. Push this repository to GitHub.
2. Open [share.streamlit.io](https://share.streamlit.io) and select **Create app**.
3. Choose Python **3.12** under **Advanced settings**, point to main file `app.py`, and add your secret:
   ```toml
   GEMINI_API_KEY = "your-google-ai-studio-key"
   ```
4. Deploy — `surplus.db` auto-initializes and seeds cleanly on startup, and demo data can be reset anytime from the sidebar.

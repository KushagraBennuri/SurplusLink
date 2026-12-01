# SurplusLink — Byte Crew (Team ID: 26NGB20260)

Cooked surplus food redistribution platform for **Next Gen Buildathon (Chapter 2)**, built by **Byte Crew** as a **6-step closed-loop Intelligent System** (`Perceive → Predict → Decide → Act → Learn → Explain`) using Python 3.12 (3.11+ compatible), SQLite, scikit-learn, pandas, Altair, Google Gemini (`google-genai`), and Streamlit.

## Prototype Highlights
- **Dual-Theme Operations Workspace**: Five-section sidebar interface (**Overview**, **Post Surplus**, **Match & Escalate**, **Donations Log**, **Analytics & Proof**) with live **Light** (Pure White + Charcoal + Emerald) and **Dark** (Deep Slate + Steel Blue + Warm Amber) modes.
- **One-Tap Repeat Donation & Multimodal AI Intake**: Busy kitchens can re-post common surpluses in one click, or type/upload a photo for Google Gemini (`gemini-4-hydrogen`) extraction with an automatic offline smart fallback and mandatory human FSSAI safety attestation.
- **Safe-Until Timer Gate & Configurable Radius**: Refuses expired batches, batches with `<15 min` remaining, or unattested listings, and filters eligible NGOs by city preset and configurable distance radius (`2–15 km`).
- **ML NGO Ranking & Two-Stage Auto-Escalation ("Next NGO, Then All")**: Logistic Regression + smoothed reply-time penalty + distance demotes unreliable nearby **Hope Kitchen (1.0 km)** below dependable NGOs. Unanswered offers escalate from Priority #1 to Priority #2, then automatically broadcast to all remaining verified NGOs in range.
- **Delivery Audit Log, Admin Verification Queue & 400-Donation Proof**: Searchable FSSAI delivery log, live approval queue for pending NGO registrations, volunteer driver dispatch, 6 live Slide-8 KPIs (including Avg Time to Claim and Share Collected Before Expiry), 30-day meals chart, zero-bias weekday forecast back-test, and 400-donation multi-seed simulation.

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

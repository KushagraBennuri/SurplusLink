# SurplusLink Mysuru — Byte Crew (Team ID: 26NGB20260)

Cooked surplus food redistribution platform for **Next Gen Buildathon (Chapter 2)**, built by **Byte Crew** as a **6-step closed-loop Intelligent System** (`Perceive → Predict → Decide → Act → Learn → Explain`) using Python, SQLite, scikit-learn, Google Gemini, and Streamlit.

## Prototype Highlights for Judges
- **One-Tap Repeat Donation & AI Intake**: Busy kitchens can re-post common surpluses in one click, or type/upload a photo for Google Gemini extraction (with automatic offline smart fallback). Human donors always confirm safety.
- **Safe-Until Timer Gate**: Refuses expired batches or food with `<15 min` remaining before expiry.
- **ML NGO Ranking & Plain-English Explanation**: Logistic Regression + smoothed waiting penalty + distance demotes nearby unreliable **Hope Kitchen (1.0 km)** below dependable NGOs farther away.
- **15-Min Auto-Escalation, Volunteer Transport & Admin Approval**: Live Accept / Decline / Ignore buttons adapt ML rankings on the spot, dispatch Mysuru volunteer drivers when an NGO lacks a vehicle, and enforce admin NGO verification.
- **Live Notifications & 30-Day Evidence**: Sidebar notification feed, 30-day meals delivered chart, unbiased weekday forecast vs. simple overall average, and a 400-donation multi-seed simulation.

---

## Team Module Ownership

| Team Member | Role & Files | Responsibilities |
|---|---|---|
| **Person 1 — Kushagra** | `db.py`, `seed.py`, `tests/test_core.py`, `surplus.db` | 3-table SQLite schema (`ngos`, `listings`, `offers`), Mysuru seed history, automated `pytest` checks, GitHub & Streamlit hosting |
| **Person 2 — Priya** | `ml_engine.py`, `simulation.py` | Logistic Regression acceptance classifier, train/test accuracy report, plain-English NGO ranking, zero-bias weekday forecast vs. simple average, 400-listing simulation |
| **Person 3 — Kriti** | `app.py`, `intake_ai.py`, `.streamlit/config.toml` | 3-tab Light Mode Streamlit UI, sidebar notifications/admin/walkthrough, direct Gemini intake parser (8s timeout) with offline smart fallback |
| **Person 4 — Apoorva** | `README.md`, Demo World & QA | Realistic Mysuru kitchens & NGOs, sample food sentences/photos, browser stress-testing, pitch deck & Devnovate submission |

---

## Quickstart (Local)

```bash
pip install -r requirements.txt
python seed.py
pytest
streamlit run app.py
```

---

## Deploy on Streamlit Community Cloud
1. Push this repository to `https://github.com/KushagraBennuri/SurplusLink`.
2. Open [share.streamlit.io](https://share.streamlit.io) → **Create app**.
3. Select repository `KushagraBennuri/SurplusLink`, branch `main`, and main file `app.py`.
4. Open **Advanced settings → Secrets** and paste:
   ```toml
   GEMINI_API_KEY = "your-google-ai-studio-key"
   ```
5. Click **Deploy!** — `surplus.db` auto-seeds cleanly on startup, and you can reset demo data anytime from the sidebar.

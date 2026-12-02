# SurplusLink Mysuru — Intelligent Surplus Food Redistribution

**Byte Crew · Team ID `26NGB20260` · Next Gen Buildathon Chapter 2**

https://surplus-link.streamlit.app/

Pure Python 3.12 + Streamlit + SQLite + scikit-learn + Altair + Google Gemini application for rescuing cooked surplus food across Mysuru before spoilage.

## Key Capabilities

- **4-Role Authentication Menu**: Salted `scrypt`-hashed credentials for **Admin**, **Donor Kitchen**, **NGO Partner**, and **Volunteer Driver**, paired with 1-click Demo Autofill on the Sign-In screen (and optional `ADMIN_PASSCODE` override via `.streamlit/secrets.toml` or environment variables).
- **Full-CRUD Admin NGO Management**: Dedicated Admin `NGO Management` page to add Mysuru NGOs (auto-provisioning their login and coordinates), edit capacity, Mysuru neighborhood, dietary policy (`Veg-Only` vs `Veg & Non-Veg`), vehicle availability, and approve/suspend partners live.
- **Interactive OpenStreetMap Coverage**: Zero-API-key Leaflet + OpenStreetMap visual map (Light OSM tiles in Light Mode, Carto Dark Matter tiles in Dark Mode) showing Mysuru donor kitchens, verified vs. pending NGOs, live `Max Dispatch Radius (km)` coverage circle, and active Donor → NGO pickup routes.
- **Operational Realism Safeguards**:
  - Dynamic Donor ↔ NGO road-adjusted Haversine distances (`km * 1.25`) from real Mysuru neighborhood coordinates.
  - Strict **Veg-Only NGO** dietary filtering on Non-Veg batches.
  - **4-Digit Pickup Handover PIN** generated on NGO claim, verified at delivery, and cleared/rotated on cancel or no-show.
  - **Volunteer Driver Fleet** capacity (`capacity_meals >= quantity`) and busy-status locking to prevent double-booking.
  - Two-stage auto-escalation (`Priority #1 -> Priority #2 -> Broadcast Pool`) + 30-minute pickup deadline no-show auto-reassignment + penalty-free donor rescind.

## Run Locally (Windows PowerShell)

```powershell
python -m pip install -r requirements.txt
python seed.py
streamlit run app.py
```

## Run Automated Checks

```powershell
python tests/test_core.py
```

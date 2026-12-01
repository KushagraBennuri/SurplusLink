"""Zero-dependency interactive OpenStreetMap (Leaflet) + free OSRM road routing + Live GPS map for Mysuru.

Renders Mysuru donor kitchens, verified NGOs (Veg-Only vs Veg & Non-Veg), pending/suspended NGOs,
the live dispatch radius coverage circle, real OSRM street-level driving routes with ETA (falling back
gracefully to Haversine lines offline), live browser GPS tracking (navigator.geolocation.watchPosition),
and 1-tap OpenStreetMap turn-by-turn navigation handoff using safe DOM textContent (zero innerHTML).
"""

from __future__ import annotations

import json
from typing import Any


def _safe_json(payload: Any) -> str:
    """Serialize data to JSON while preventing script-tag breakout."""
    return json.dumps(payload, ensure_ascii=True).replace("</", "<\\/")


def build_osm_directions_url(
    origin_lat: float,
    origin_lng: float,
    dest_lat: float,
    dest_lng: float,
) -> str:
    """Build a free OpenStreetMap OSRM turn-by-turn driving directions URL."""
    return (
        "https://www.openstreetmap.org/directions"
        f"?engine=fossgis_osrm_car&route={float(origin_lat):.5f}%2C{float(origin_lng):.5f}"
        f"%3B{float(dest_lat):.5f}%2C{float(dest_lng):.5f}"
    )


def build_mysuru_osm_html(
    center_lat: float,
    center_lng: float,
    radius_km: float,
    ngos: list[dict[str, Any]],
    kitchens: list[dict[str, Any]] | None = None,
    routes: list[dict[str, Any]] | None = None,
    theme_mode: str = "light",
    height_px: int = 470,
    focus_label: str = "Mysuru Coverage Center",
    show_radius_circle: bool = True,
    enable_osrm_routing: bool = True,
    enable_live_gps: bool = True,
) -> str:
    """Return a self-contained Leaflet + OpenStreetMap + OSRM + Live GPS HTML document for Mysuru."""
    is_dark = theme_mode == "dark"

    tile_url = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    tile_attr = "&copy; OpenStreetMap contributors"
    dark_tile_css = (
        """
  #mysuru-map .leaflet-tile-pane {
    filter: invert(100%) hue-rotate(180deg) brightness(92%) contrast(92%);
  }
  .leaflet-control-attribution {
    background: rgba(17, 24, 39, 0.82) !important;
    color: #94A3B8 !important;
  }
  .leaflet-control-attribution a {
    color: #38BDF8 !important;
  }"""
        if is_dark
        else ""
    )

    palette = {
        "surface": "#111827" if is_dark else "#F8FAFC",
        "elevated": "#1E293B" if is_dark else "#FFFFFF",
        "border": "#1E293B" if is_dark else "#E2E8F0",
        "border_strong": "#334155" if is_dark else "#CBD5E1",
        "ink": "#F8FAFC" if is_dark else "#111827",
        "muted": "#94A3B8" if is_dark else "#475569",
        "verified": "#38BDF8" if is_dark else "#059669",
        "veg_only": "#818CF8" if is_dark else "#0D9488",
        "pending": "#64748B",
        "kitchen": "#F59E0B" if is_dark else "#D97706",
        "route_claimed": "#38BDF8" if is_dark else "#059669",
        "route_pending": "#F59E0B" if is_dark else "#D97706",
        "gps": "#2563EB" if not is_dark else "#60A5FA",
        "ring": "#0B1120" if is_dark else "#FFFFFF",
    }

    safe_ngos = [
        {
            "name": str(n.get("name", "")),
            "location": str(n.get("location", "Mysuru")),
            "lat": float(n.get("latitude", center_lat)),
            "lng": float(n.get("longitude", center_lng)),
            "capacity": int(n.get("capacity", 0)),
            "has_vehicle": bool(n.get("has_vehicle", True)),
            "veg_only": bool(n.get("veg_only", False)),
            "status": str(n.get("verification_status", "verified" if n.get("is_verified") else "pending")),
            "acceptance_pct": round(float(n.get("smoothed_acceptance_rate", 0.5)) * 100.0, 0),
            "reg_id": str(n.get("registration_id", "")),
        }
        for n in (ngos or [])
    ]

    safe_kitchens = [
        {
            "name": str(k.get("name", "")),
            "location": str(k.get("location", "Mysuru")),
            "lat": float(k.get("latitude", center_lat)),
            "lng": float(k.get("longitude", center_lng)),
            "active_count": int(k.get("active_count", 0)),
            "delivered_meals": int(k.get("delivered_meals", 0)),
        }
        for k in (kitchens or [])
    ]

    safe_routes = [
        {
            "listing_id": int(r.get("listing_id", 0)),
            "donor_name": str(r.get("donor_name", "")),
            "donor_location": str(r.get("donor_location", "")),
            "donor_lat": float(r.get("donor_lat", center_lat)),
            "donor_lng": float(r.get("donor_lng", center_lng)),
            "ngo_name": str(r.get("ngo_name", "")),
            "ngo_location": str(r.get("ngo_location", "")),
            "ngo_lat": float(r.get("ngo_lat", center_lat)),
            "ngo_lng": float(r.get("ngo_lng", center_lng)),
            "food_item": str(r.get("food_item", "")),
            "quantity": int(r.get("quantity", 0)),
            "is_veg": bool(r.get("is_veg", True)),
            "allergens": str(r.get("allergens") or ""),
            "allergen_notes": str(r.get("allergen_notes") or ""),
            "perishability_type": str(r.get("perishability_type") or "perishable"),
            "status": str(r.get("listing_status", "open")),
            "distance_km": float(r.get("distance_km", 0.0)),
            "assigned_driver": str(r.get("assigned_driver") or "Pending assignment"),
            "osm_url": build_osm_directions_url(
                float(r.get("donor_lat", center_lat)),
                float(r.get("donor_lng", center_lng)),
                float(r.get("ngo_lat", center_lat)),
                float(r.get("ngo_lng", center_lng)),
            ),
        }
        for r in (routes or [])
    ]

    map_config = {
        "center": [float(center_lat), float(center_lng)],
        "radius_m": float(radius_km) * 1000.0,
        "radius_km": float(radius_km),
        "focus_label": str(focus_label),
        "show_radius": bool(show_radius_circle),
        "enable_osrm": bool(enable_osrm_routing),
        "enable_gps": bool(enable_live_gps),
        "tile_url": tile_url,
        "tile_attr": tile_attr,
        "palette": palette,
        "ngos": safe_ngos,
        "kitchens": safe_kitchens,
        "routes": safe_routes,
    }
    config_json = _safe_json(map_config)
    toolbar_h = 46 if enable_live_gps else 0
    map_height = max(250, int(height_px) - 54 - toolbar_h)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<style>
  html, body {{
    margin: 0;
    padding: 0;
    background: {palette["surface"]};
    color: {palette["ink"]};
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  }}
  .sl-map-shell {{
    border: 1px solid {palette["border_strong"]};
    border-radius: 10px;
    overflow: hidden;
    background: {palette["surface"]};
  }}
  .sl-map-toolbar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    border-bottom: 1px solid {palette["border"]};
    background: {palette["surface"]};
    font-size: 12px;
  }}
  .sl-toolbar-actions {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }}
  .sl-map-btn {{
    appearance: none;
    border: 1px solid {palette["border_strong"]};
    background: {palette["elevated"]};
    color: {palette["ink"]};
    border-radius: 7px;
    padding: 6px 11px;
    min-height: 32px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }}
  .sl-map-btn:hover {{
    border-color: {palette["verified"]};
  }}
  .sl-map-btn-active {{
    background: {palette["gps"]};
    border-color: {palette["gps"]};
    color: #FFFFFF;
  }}
  .sl-gps-readout {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 11.5px;
    color: {palette["muted"]};
  }}
  #mysuru-map {{
    width: 100%;
    height: {map_height}px;
    background: {palette["surface"]};
  }}{dark_tile_css}
  .sl-map-legend {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    padding: 9px 12px;
    border-top: 1px solid {palette["border"]};
    font-size: 11.5px;
    color: {palette["muted"]};
    background: {palette["surface"]};
  }}
  .sl-leg-item {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    white-space: nowrap;
  }}
  .sl-dot {{
    width: 10px;
    height: 10px;
    border-radius: 50%;
    display: inline-block;
    border: 1.5px solid {palette["ring"]};
  }}
  .sl-line {{
    width: 16px;
    height: 3px;
    display: inline-block;
    border-radius: 2px;
  }}
  .leaflet-popup-content-wrapper {{
    background: {palette["surface"]};
    color: {palette["ink"]};
    border: 1px solid {palette["border_strong"]};
    border-radius: 8px;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.16);
  }}
  .leaflet-popup-tip {{
    background: {palette["surface"]};
  }}
  .sl-pop-title {{
    font-weight: 700;
    font-size: 13px;
    margin-bottom: 4px;
    color: {palette["ink"]};
  }}
  .sl-pop-line {{
    font-size: 12px;
    line-height: 1.45;
    color: {palette["muted"]};
  }}
  .sl-pop-link {{
    display: inline-block;
    margin-top: 6px;
    font-size: 12px;
    font-weight: 600;
    color: {palette["verified"]};
    text-decoration: underline;
  }}
</style>
</head>
<body>
<div class="sl-map-shell">
  <div class="sl-map-toolbar" id="mysuru-toolbar"></div>
  <div id="mysuru-map"></div>
  <div class="sl-map-legend" id="mysuru-legend"></div>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
(function() {{
  const cfg = {config_json};
  const pal = cfg.palette;

  function haversineRoadKm(lat1, lng1, lat2, lng2) {{
    const R = 6371.0;
    const toRad = function(d) {{ return d * Math.PI / 180.0; }};
    const dLat = toRad(lat2 - lat1);
    const dLng = toRad(lng2 - lng1);
    const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
              Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) *
              Math.sin(dLng / 2) * Math.sin(dLng / 2);
    const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
    return Math.max(0.2, R * c * 1.25);
  }}

  function makePopupNode(title, lines, linkUrl, linkLabel) {{
    const box = document.createElement("div");
    const h = document.createElement("div");
    h.className = "sl-pop-title";
    h.textContent = title;
    box.appendChild(h);
    lines.forEach(function(text) {{
      if (!text) return;
      const p = document.createElement("div");
      p.className = "sl-pop-line";
      p.textContent = text;
      box.appendChild(p);
    }});
    if (linkUrl && linkLabel) {{
      const a = document.createElement("a");
      a.className = "sl-pop-link";
      a.href = linkUrl;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = linkLabel;
      box.appendChild(a);
    }}
    return box;
  }}

  function addLegendDot(parent, color, label, dashed) {{
    const item = document.createElement("span");
    item.className = "sl-leg-item";
    const dot = document.createElement("span");
    dot.className = "sl-dot";
    dot.style.background = color;
    if (dashed) {{
      dot.style.borderStyle = "dashed";
      dot.style.borderColor = color;
      dot.style.background = "transparent";
    }}
    const txt = document.createElement("span");
    txt.textContent = label;
    item.appendChild(dot);
    item.appendChild(txt);
    parent.appendChild(item);
  }}

  function addLegendLine(parent, color, label, dashed) {{
    const item = document.createElement("span");
    item.className = "sl-leg-item";
    const line = document.createElement("span");
    line.className = "sl-line";
    if (dashed) {{
      line.style.borderTop = "2px dashed " + color;
      line.style.height = "0px";
    }} else {{
      line.style.background = color;
    }}
    const txt = document.createElement("span");
    txt.textContent = label;
    item.appendChild(line);
    item.appendChild(txt);
    parent.appendChild(item);
  }}

  const toolbar = document.getElementById("mysuru-toolbar");
  const statusEl = document.createElement("span");
  statusEl.className = "sl-gps-readout";
  statusEl.textContent = cfg.routes.length > 0
    ? "OSRM Road Routing: Loading " + cfg.routes.length + " active route(s)..."
    : "OpenStreetMap Mysuru · Live GPS ready";

  let gpsBtn = null;
  let navLink = null;
  if (cfg.enable_gps) {{
    const actions = document.createElement("div");
    actions.className = "sl-toolbar-actions";

    gpsBtn = document.createElement("button");
    gpsBtn.type = "button";
    gpsBtn.className = "sl-map-btn";
    gpsBtn.textContent = "Track My Live GPS";
    actions.appendChild(gpsBtn);

    if (cfg.routes.length > 0 && cfg.routes[0].osm_url) {{
      navLink = document.createElement("a");
      navLink.className = "sl-map-btn";
      navLink.href = cfg.routes[0].osm_url;
      navLink.target = "_blank";
      navLink.rel = "noopener noreferrer";
      navLink.textContent = "Open OSM Directions";
      actions.appendChild(navLink);
    }}

    toolbar.appendChild(actions);
    toolbar.appendChild(statusEl);
  }} else {{
    toolbar.style.display = "none";
  }}

  const legend = document.getElementById("mysuru-legend");
  addLegendDot(legend, pal.verified, "Verified NGO (Veg & Non-Veg)", false);
  addLegendDot(legend, pal.veg_only, "Verified NGO (Veg-Only)", false);
  addLegendDot(legend, pal.pending, "Pending / Suspended NGO", true);
  addLegendDot(legend, pal.kitchen, "Mysuru Donor Kitchen", false);
  if (cfg.enable_gps) {{
    addLegendDot(legend, pal.gps, "Live Browser GPS", false);
  }}
  addLegendLine(legend, pal.route_claimed, "OSRM Road Route", false);
  if (cfg.show_radius) {{
    addLegendLine(legend, pal.verified, "Dispatch Radius (" + cfg.radius_km.toFixed(1) + " km)", true);
  }}

  if (typeof L === "undefined") {{
    const el = document.getElementById("mysuru-map");
    el.style.display = "flex";
    el.style.alignItems = "center";
    el.style.justifyContent = "center";
    el.style.padding = "20px";
    el.textContent = "OpenStreetMap tiles require internet access in your browser.";
    return;
  }}

  const map = L.map("mysuru-map", {{
    center: cfg.center,
    zoom: 12,
    scrollWheelZoom: false
  }});

  L.tileLayer(cfg.tile_url, {{
    maxZoom: 18,
    attribution: cfg.tile_attr
  }}).addTo(map);

  const boundsPoints = [cfg.center];

  if (cfg.show_radius && cfg.radius_m > 0) {{
    L.circle(cfg.center, {{
      radius: cfg.radius_m,
      color: pal.verified,
      weight: 1.8,
      dashArray: "6 6",
      fillColor: pal.verified,
      fillOpacity: 0.08
    }}).addTo(map).bindPopup(
      makePopupNode(cfg.focus_label, [
        "Active Dispatch Radius: " + cfg.radius_km.toFixed(1) + " km",
        "Only verified Mysuru NGOs within this road distance receive alerts."
      ])
    );
  }}

  cfg.kitchens.forEach(function(k) {{
    boundsPoints.push([k.lat, k.lng]);
    L.circleMarker([k.lat, k.lng], {{
      radius: 7,
      fillColor: pal.kitchen,
      color: pal.ring,
      weight: 2,
      fillOpacity: 0.95
    }}).addTo(map).bindPopup(
      makePopupNode(k.name, [
        "Role: Mysuru Donor Kitchen",
        "Area: " + k.location,
        "Active Batches: " + k.active_count + " | Delivered Meals: " + k.delivered_meals
      ])
    );
  }});

  cfg.ngos.forEach(function(n) {{
    boundsPoints.push([n.lat, n.lng]);
    const isVerified = n.status === "verified";
    const fill = !isVerified ? pal.pending : (n.veg_only ? pal.veg_only : pal.verified);
    L.circleMarker([n.lat, n.lng], {{
      radius: isVerified ? 8.5 : 7,
      fillColor: fill,
      color: pal.ring,
      weight: 2,
      dashArray: isVerified ? null : "4 3",
      fillOpacity: isVerified ? 0.95 : 0.65
    }}).addTo(map).bindPopup(
      makePopupNode(n.name, [
        "Status: " + n.status.toUpperCase() + (n.reg_id ? " (" + n.reg_id + ")" : ""),
        "Area: " + n.location,
        "Capacity: " + n.capacity + " meals | Diet: " + (n.veg_only ? "Veg Only" : "Veg & Non-Veg"),
        "Transport: " + (n.has_vehicle ? "Own Vehicle" : "Needs Volunteer Driver"),
        "Smoothed Acceptance: " + n.acceptance_pct + "%"
      ])
    );
  }});

  let osrmLoadedCount = 0;
  let osrmTotalCount = Math.min(cfg.routes.length, 6);

  function buildRouteLines(rt, roadKmText, etaText, sourceLabel) {{
    const allergenText = rt.allergens
      ? rt.allergens + (rt.allergen_notes ? " (Note: " + rt.allergen_notes + ")" : "")
      : (rt.allergen_notes ? "Note: " + rt.allergen_notes : "None declared");
    return [
      "From: " + rt.donor_name + " (" + rt.donor_location + ")",
      "To: " + rt.ngo_name + " (" + rt.ngo_location + ")",
      "Quantity: " + rt.quantity + " meals (" + (rt.is_veg ? "Veg" : "Non-Veg") + ")",
      "Allergens: " + allergenText,
      "Category: " + (rt.perishability_type === "non_perishable" ? "Non-Perishable (Dry Goods)" : "Perishable (Cooked/Fresh)"),
      "Road Distance: " + roadKmText + (etaText ? " | Drive ETA: " + etaText : "") + " (" + sourceLabel + ")",
      "Stage: " + rt.status.toUpperCase() + " | Transport: " + rt.assigned_driver
    ];
  }}

  cfg.routes.forEach(function(rt, idx) {{
    const isClaimed = rt.status === "claimed";
    const pts = [[rt.donor_lat, rt.donor_lng], [rt.ngo_lat, rt.ngo_lng]];
    boundsPoints.push([rt.donor_lat, rt.donor_lng]);
    boundsPoints.push([rt.ngo_lat, rt.ngo_lng]);

    const poly = L.polyline(pts, {{
      color: isClaimed ? pal.route_claimed : pal.route_pending,
      weight: isClaimed ? 4 : 2.5,
      opacity: isClaimed ? 0.92 : 0.72,
      dashArray: isClaimed ? null : "7 6"
    }}).addTo(map);

    poly.bindPopup(
      makePopupNode(
        "Batch #" + rt.listing_id + " · " + rt.food_item,
        buildRouteLines(rt, "~" + rt.distance_km.toFixed(1) + " km", "", "Haversine estimate"),
        rt.osm_url,
        "Open Turn-by-Turn OSM Directions"
      )
    );

    if (cfg.enable_osrm && idx < 6) {{
      const osrmEndpoint =
        "https://router.project-osrm.org/route/v1/driving/" +
        rt.donor_lng.toFixed(5) + "," + rt.donor_lat.toFixed(5) + ";" +
        rt.ngo_lng.toFixed(5) + "," + rt.ngo_lat.toFixed(5) +
        "?overview=full&geometries=geojson";

      fetch(osrmEndpoint)
        .then(function(resp) {{ return resp.ok ? resp.json() : null; }})
        .then(function(data) {{
          if (!data || !data.routes || !data.routes.length) return;
          const best = data.routes[0];
          const coords = best.geometry && best.geometry.coordinates ? best.geometry.coordinates : [];
          if (coords.length >= 2) {{
            const latLngs = coords.map(function(c) {{ return [c[1], c[0]]; }});
            poly.setLatLngs(latLngs);
          }}
          const km = (best.distance / 1000.0).toFixed(1) + " km";
          const etaMin = Math.max(2, Math.round(best.duration / 60.0)) + " min";
          poly.bindPopup(
            makePopupNode(
              "Batch #" + rt.listing_id + " · " + rt.food_item,
              buildRouteLines(rt, km, etaMin, "Live OSRM street route"),
              rt.osm_url,
              "Open Turn-by-Turn OSM Directions"
            )
          );
          osrmLoadedCount += 1;
          if (osrmLoadedCount === 1) {{
            statusEl.textContent = "OSRM Live Route: " + km + " · ETA " + etaMin + " (" + rt.donor_name + " -> " + rt.ngo_name + ")";
          }} else if (osrmLoadedCount === osrmTotalCount) {{
            statusEl.textContent = "OSRM Street Routing active (" + osrmLoadedCount + " route(s) synced)";
          }}
        }})
        .catch(function() {{
          if (osrmLoadedCount === 0) {{
            statusEl.textContent = "Offline fallback: Mysuru Haversine road estimates active";
          }}
        }});
    }}
  }});

  if (boundsPoints.length > 1) {{
    map.fitBounds(L.latLngBounds(boundsPoints).pad(0.14), {{ maxZoom: 13 }});
  }}

  // Live Browser GPS tracking via navigator.geolocation.watchPosition
  let gpsWatchId = null;
  let gpsMarker = null;
  let gpsCircle = null;

  function stopGps() {{
    if (gpsWatchId !== null && navigator.geolocation) {{
      navigator.geolocation.clearWatch(gpsWatchId);
      gpsWatchId = null;
    }}
    if (gpsBtn) {{
      gpsBtn.classList.remove("sl-map-btn-active");
      gpsBtn.textContent = "Track My Live GPS";
    }}
  }}

  if (gpsBtn) {{
    gpsBtn.addEventListener("click", function() {{
      if (gpsWatchId !== null) {{
        stopGps();
        statusEl.textContent = "Live GPS paused.";
        return;
      }}
      if (!navigator.geolocation) {{
        statusEl.textContent = "Browser GPS not supported on this device.";
        return;
      }}
      gpsBtn.classList.add("sl-map-btn-active");
      gpsBtn.textContent = "Stop Live GPS";
      statusEl.textContent = "Requesting device GPS lock...";

      gpsWatchId = navigator.geolocation.watchPosition(
        function(pos) {{
          const lat = pos.coords.latitude;
          const lng = pos.coords.longitude;
          const acc = Math.round(pos.coords.accuracy || 25);

          if (!gpsMarker) {{
            gpsMarker = L.circleMarker([lat, lng], {{
              radius: 8,
              fillColor: pal.gps,
              color: "#FFFFFF",
              weight: 3,
              fillOpacity: 1.0
            }}).addTo(map);
            gpsCircle = L.circle([lat, lng], {{
              radius: Math.min(400, Math.max(20, acc)),
              color: pal.gps,
              weight: 1,
              fillColor: pal.gps,
              fillOpacity: 0.14
            }}).addTo(map);
            map.setView([lat, lng], Math.max(map.getZoom(), 13));
          }} else {{
            gpsMarker.setLatLng([lat, lng]);
            gpsCircle.setLatLng([lat, lng]);
            gpsCircle.setRadius(Math.min(400, Math.max(20, acc)));
          }}

          const targetLat = cfg.routes.length > 0 ? cfg.routes[0].donor_lat : cfg.center[0];
          const targetLng = cfg.routes.length > 0 ? cfg.routes[0].donor_lng : cfg.center[1];
          const targetLabel = cfg.routes.length > 0 ? cfg.routes[0].donor_name : cfg.focus_label;
          const distKm = haversineRoadKm(lat, lng, targetLat, targetLng);

          gpsMarker.bindPopup(
            makePopupNode("Your Live GPS Location", [
              "Coordinates: " + lat.toFixed(5) + ", " + lng.toFixed(5),
              "Accuracy: +/- " + acc + " m",
              "Est. road distance to " + targetLabel + ": " + distKm.toFixed(1) + " km"
            ])
          );
          statusEl.textContent = "Live GPS locked (+/-" + acc + "m) · " + distKm.toFixed(1) + " km to " + targetLabel;

          if (navLink) {{
            navLink.href =
              "https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=" +
              lat.toFixed(5) + "%2C" + lng.toFixed(5) + "%3B" +
              targetLat.toFixed(5) + "%2C" + targetLng.toFixed(5);
            navLink.textContent = "Navigate from My GPS";
          }}
        }},
        function(err) {{
          stopGps();
          statusEl.textContent = "GPS unavailable (" + (err && err.message ? err.message : "permission denied") + ").";
        }},
        {{ enableHighAccuracy: true, maximumAge: 5000, timeout: 12000 }}
      );
    }});
  }}
}})();
</script>
</body>
</html>"""


def render_mysuru_osm_map(
    center_lat: float,
    center_lng: float,
    radius_km: float,
    ngos: list[dict[str, Any]],
    kitchens: list[dict[str, Any]] | None = None,
    routes: list[dict[str, Any]] | None = None,
    theme_mode: str = "light",
    height_px: int = 470,
    focus_label: str = "Mysuru Coverage Center",
    show_radius_circle: bool = True,
    enable_osrm_routing: bool = True,
    enable_live_gps: bool = True,
) -> None:
    """Render the interactive OpenStreetMap + OSRM + Live GPS Mysuru map inside Streamlit."""
    import streamlit.components.v1 as components

    doc = build_mysuru_osm_html(
        center_lat=center_lat,
        center_lng=center_lng,
        radius_km=radius_km,
        ngos=ngos,
        kitchens=kitchens,
        routes=routes,
        theme_mode=theme_mode,
        height_px=height_px,
        focus_label=focus_label,
        show_radius_circle=show_radius_circle,
        enable_osrm_routing=enable_osrm_routing,
        enable_live_gps=enable_live_gps,
    )
    components.html(doc, height=height_px, scrolling=False)

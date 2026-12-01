"""Dual-theme design system (Light: Pure White/Charcoal/Emerald; Dark: Deep Slate/Steel Blue/Warm Amber)
and theme-synchronized Altair chart builders for SurplusLink.
"""

from __future__ import annotations

import html
from typing import Any

import streamlit as st

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "name": "Light",
        "bg_canvas": "#FFFFFF",
        "bg_surface": "#F8FAFC",
        "bg_elevated": "#F1F5F9",
        "bg_sidebar": "#F8FAFC",
        "border": "#E2E8F0",
        "border_strong": "#CBD5E1",
        "text_primary": "#111827",
        "text_secondary": "#475569",
        "text_muted": "#64748B",
        "accent": "#059669",
        "accent_hover": "#047857",
        "accent_text": "#FFFFFF",
        "accent_soft": "#ECFDF5",
        "accent_border": "#A7F3D0",
        "warn": "#D97706",
        "warn_soft": "#FFFBEB",
        "warn_border": "#FDE68A",
        "warn_text": "#92400E",
        "danger": "#DC2626",
        "danger_soft": "#FEF2F2",
        "danger_border": "#FECACA",
        "danger_text": "#991B1B",
        "info_soft": "#F8FAFC",
        "info_border": "#CBD5E1",
        "info_text": "#1E293B",
        "chart_primary": "#059669",
        "chart_secondary": "#0F172A",
        "chart_baseline": "#94A3B8",
        "chart_grid": "#E2E8F0",
        "chart_axis": "#475569",
    },
    "dark": {
        "name": "Dark",
        "bg_canvas": "#0B1120",
        "bg_surface": "#111827",
        "bg_elevated": "#1E293B",
        "bg_sidebar": "#0F172A",
        "border": "#1E293B",
        "border_strong": "#334155",
        "text_primary": "#F8FAFC",
        "text_secondary": "#CBD5E1",
        "text_muted": "#94A3B8",
        "accent": "#0284C7",
        "accent_hover": "#0369A1",
        "accent_text": "#FFFFFF",
        "accent_soft": "#0C2538",
        "accent_border": "#0369A1",
        "warn": "#F59E0B",
        "warn_soft": "#2A1F0D",
        "warn_border": "#92400E",
        "warn_text": "#FCD34D",
        "danger": "#EF4444",
        "danger_soft": "#2A1215",
        "danger_border": "#991B1B",
        "danger_text": "#FCA5A5",
        "info_soft": "#111C2E",
        "info_border": "#1E3A5F",
        "info_text": "#E0F2FE",
        "chart_primary": "#38BDF8",
        "chart_secondary": "#F59E0B",
        "chart_baseline": "#475569",
        "chart_grid": "#1E293B",
        "chart_axis": "#94A3B8",
    },
}


def get_theme(mode: str) -> dict[str, str]:
    """Return color tokens for 'light' or 'dark'."""
    return THEMES["dark"] if mode == "dark" else THEMES["light"]


def inject_theme_css(mode: str) -> None:
    """Inject clean typography, tabular numerals, single-elevation surfaces, and Light/Dark CSS tokens."""
    t = get_theme(mode)
    accent_highlight = "#38BDF8" if mode == "dark" else t["accent"]

    css = f"""
    <style>
      @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&family=Plus+Jakarta+Sans:wght@600;700&display=swap');

      :root {{
        --sl-canvas: {t['bg_canvas']};
        --sl-surface: {t['bg_surface']};
        --sl-elevated: {t['bg_elevated']};
        --sl-sidebar: {t['bg_sidebar']};
        --sl-border: {t['border']};
        --sl-border-strong: {t['border_strong']};
        --sl-ink: {t['text_primary']};
        --sl-ink-secondary: {t['text_secondary']};
        --sl-ink-muted: {t['text_muted']};
        --sl-accent: {t['accent']};
        --sl-accent-hi: {accent_highlight};
        --sl-accent-hover: {t['accent_hover']};
        --sl-accent-text: {t['accent_text']};
        --sl-warn: {t['warn']};
        --sl-danger: {t['danger']};
      }}

      html, body, [data-testid="stAppViewContainer"], .stApp {{
        background-color: var(--sl-canvas) !important;
        color: var(--sl-ink) !important;
        font-family: 'DM Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
      }}

      [data-testid="stHeader"] {{
        background-color: var(--sl-canvas) !important;
        border-bottom: 1px solid var(--sl-border);
      }}

      [data-testid="stSidebar"] {{
        background-color: var(--sl-sidebar) !important;
        border-right: 1px solid var(--sl-border) !important;
      }}

      [data-testid="stSidebar"] * {{
        color: var(--sl-ink);
      }}

      .block-container {{
        padding-top: 3.75rem !important;
        padding-bottom: 3rem !important;
        max-width: 1240px !important;
      }}

      h1, h2, h3, h4, .sl-display {{
        font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif !important;
        color: var(--sl-ink) !important;
        letter-spacing: -0.02em;
        text-wrap: balance;
      }}

      p, li, label, .stMarkdown, [data-testid="stText"] {{
        color: var(--sl-ink-secondary);
      }}

      .sl-mono, [data-testid="stMetricValue"], [data-testid="stDataFrame"] td {{
        font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace !important;
        font-variant-numeric: tabular-nums !important;
      }}

      /* Sidebar brand lockup */
      .sl-brand {{
        padding: 0.25rem 0 0.9rem 0;
        border-bottom: 1px solid var(--sl-border);
        margin-bottom: 1rem;
      }}
      .sl-brand-title {{
        font-family: 'Plus Jakarta Sans', sans-serif;
        font-size: 1.25rem;
        font-weight: 700;
        color: var(--sl-ink);
        letter-spacing: -0.03em;
        line-height: 1.2;
      }}
      .sl-brand-meta {{
        font-size: 0.75rem;
        color: var(--sl-ink-muted);
        margin-top: 0.25rem;
      }}
      .sl-user-card {{
        background: var(--sl-elevated);
        border: 1px solid var(--sl-border);
        border-radius: 8px;
        padding: 0.65rem 0.75rem;
        margin-bottom: 0.75rem;
      }}
      .sl-user-role {{
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.68rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--sl-accent-hi);
      }}
      .sl-user-name {{
        font-family: 'Plus Jakarta Sans', sans-serif;
        font-size: 0.92rem;
        font-weight: 600;
        color: var(--sl-ink);
        margin-top: 0.15rem;
      }}
      .sl-user-handle {{
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.72rem;
        color: var(--sl-ink-muted);
        margin-top: 0.1rem;
      }}

      /* Page header */
      .sl-page-header {{
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        align-items: flex-end;
        gap: 1rem;
        padding-bottom: 1.25rem;
        margin-bottom: 1.5rem;
        border-bottom: 1px solid var(--sl-border);
      }}
      .sl-breadcrumb {{
        font-size: 0.78rem;
        font-weight: 500;
        color: var(--sl-ink-muted);
        margin-bottom: 0.35rem;
      }}
      .sl-page-title {{
        font-family: 'Plus Jakarta Sans', sans-serif;
        font-size: 1.75rem;
        font-weight: 700;
        color: var(--sl-ink);
        line-height: 1.2;
        margin: 0;
      }}
      .sl-page-sub {{
        font-size: 0.92rem;
        color: var(--sl-ink-secondary);
        margin-top: 0.35rem;
        max-width: 68ch;
      }}
      .sl-header-context {{
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.76rem;
        color: var(--sl-ink-muted);
        text-align: right;
      }}

      /* KPI grid (single elevation, hairline divided) */
      .sl-kpi-grid {{
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
        gap: 0.9rem;
        margin-bottom: 1.5rem;
      }}
      .sl-kpi-grid-3 {{
        grid-template-columns: repeat(3, minmax(0, 1fr));
      }}
      .sl-kpi-grid-4 {{
        grid-template-columns: repeat(4, minmax(0, 1fr));
      }}
      @media (max-width: 960px) {{
        .sl-kpi-grid-3, .sl-kpi-grid-4 {{
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }}
      }}
      @media (max-width: 600px) {{
        .sl-kpi-grid-3, .sl-kpi-grid-4 {{
          grid-template-columns: 1fr;
        }}
      }}
      .sl-kpi-card {{
        background: var(--sl-surface);
        border: 1px solid var(--sl-border);
        border-radius: 10px;
        padding: 1rem 1.1rem;
      }}
      .sl-kpi-label {{
        font-size: 0.78rem;
        font-weight: 500;
        color: var(--sl-ink-muted);
        margin-bottom: 0.45rem;
      }}
      .sl-kpi-value {{
        font-family: 'JetBrains Mono', monospace;
        font-variant-numeric: tabular-nums;
        font-size: 1.5rem;
        font-weight: 600;
        color: var(--sl-ink);
        line-height: 1.15;
      }}
      .sl-kpi-sub {{
        font-size: 0.75rem;
        color: var(--sl-ink-muted);
        margin-top: 0.4rem;
      }}
      .sl-kpi-sub.positive {{
        color: {t['accent'] if mode == 'light' else '#34D399'};
      }}
      .sl-kpi-sub.warn {{
        color: {t['warn']};
      }}

      /* 6-Step Closed-Loop Strip */
      .sl-loop-grid {{
        display: grid;
        grid-template-columns: repeat(6, minmax(0, 1fr));
        gap: 0.65rem;
        margin: 1rem 0 1.5rem 0;
      }}
      @media (max-width: 960px) {{
        .sl-loop-grid {{
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }}
      }}
      .sl-loop-step {{
        background: var(--sl-surface);
        border: 1px solid var(--sl-border);
        border-radius: 8px;
        padding: 0.8rem 0.9rem;
      }}
      .sl-loop-num {{
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.72rem;
        font-weight: 600;
        color: var(--sl-accent-hi);
      }}
      .sl-loop-name {{
        font-family: 'Plus Jakarta Sans', sans-serif;
        font-size: 0.88rem;
        font-weight: 600;
        color: var(--sl-ink);
        margin-top: 0.2rem;
      }}
      .sl-loop-desc {{
        font-size: 0.76rem;
        color: var(--sl-ink-muted);
        margin-top: 0.25rem;
        line-height: 1.4;
      }}

      /* Clean hairline callouts (no thick left stripe) */
      .sl-callout {{
        border-radius: 8px;
        padding: 0.9rem 1.05rem;
        font-size: 0.88rem;
        line-height: 1.55;
        margin: 0.75rem 0 1rem 0;
        border: 1px solid var(--sl-border);
        background: var(--sl-surface);
        color: var(--sl-ink);
      }}
      .sl-callout-info {{
        background: {t['info_soft']};
        border-color: {t['info_border']};
        color: {t['info_text']};
      }}
      .sl-callout-success {{
        background: {t['accent_soft']};
        border-color: {t['accent_border']};
        color: {t['text_primary']};
      }}
      .sl-callout-warn {{
        background: {t['warn_soft']};
        border-color: {t['warn_border']};
        color: {t['warn_text']};
      }}
      .sl-callout-danger {{
        background: {t['danger_soft']};
        border-color: {t['danger_border']};
        color: {t['danger_text']};
      }}

      /* Section titles */
      .sl-section-title {{
        font-family: 'Plus Jakarta Sans', sans-serif;
        font-size: 1.05rem;
        font-weight: 600;
        color: var(--sl-ink);
        margin: 1.25rem 0 0.65rem 0;
      }}
      .sl-meta-line {{
        font-size: 0.8rem;
        color: var(--sl-ink-muted);
      }}

      /* Activity items in sidebar & overview */
      .sl-feed-item {{
        padding: 0.55rem 0;
        border-bottom: 1px solid var(--sl-border);
        font-size: 0.78rem;
        line-height: 1.45;
      }}
      .sl-feed-item:last-child {{
        border-bottom: none;
      }}
      .sl-feed-head {{
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.7rem;
        color: var(--sl-ink-muted);
        display: flex;
        justify-content: space-between;
        gap: 0.5rem;
      }}
      .sl-feed-tag-success {{
        color: {t['accent'] if mode == 'light' else '#34D399'};
        font-weight: 600;
      }}
      .sl-feed-tag-warning {{
        color: {t['warn']};
        font-weight: 600;
      }}
      .sl-feed-tag-info {{
        color: var(--sl-accent-hi);
        font-weight: 600;
      }}
      .sl-feed-text {{
        color: var(--sl-ink-secondary);
        margin-top: 0.18rem;
      }}

      /* Buttons */
      .stButton > button, .stFormSubmitButton > button {{
        border-radius: 8px !important;
        font-family: 'DM Sans', sans-serif !important;
        font-weight: 500 !important;
        font-size: 0.86rem !important;
        padding: 0.45rem 0.95rem !important;
        transition: background-color 150ms ease, border-color 150ms ease !important;
      }}
      .stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] {{
        background-color: var(--sl-accent) !important;
        color: var(--sl-accent-text) !important;
        border: 1px solid var(--sl-accent) !important;
      }}
      .stButton > button[kind="primary"]:hover, .stFormSubmitButton > button[kind="primary"]:hover {{
        background-color: var(--sl-accent-hover) !important;
        border-color: var(--sl-accent-hover) !important;
      }}
      .stButton > button[kind="secondary"], .stFormSubmitButton > button[kind="secondary"] {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
        border: 1px solid var(--sl-border-strong) !important;
      }}
      .stButton > button[kind="secondary"]:hover {{
        background-color: var(--sl-elevated) !important;
        border-color: var(--sl-accent-hi) !important;
      }}

      /* Form inputs & selects */
      .stTextInput input, .stTextArea textarea, .stNumberInput input,
      [data-baseweb="select"] > div {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
        border-color: var(--sl-border-strong) !important;
        border-radius: 8px !important;
      }}
      [data-testid="stForm"] {{
        background-color: var(--sl-surface) !important;
        border: 1px solid var(--sl-border) !important;
        border-radius: 10px !important;
        padding: 1.25rem !important;
      }}

      /* Radio navigation styling in sidebar */
      [data-testid="stSidebar"] .stRadio > div {{
        gap: 0.25rem;
      }}
      [data-testid="stSidebar"] .stRadio label {{
        background: transparent;
        border-radius: 7px;
        padding: 0.4rem 0.55rem;
        margin: 0 !important;
        transition: background-color 150ms ease;
      }}
      [data-testid="stSidebar"] .stRadio label:hover {{
        background: var(--sl-elevated);
      }}

      /* Tables */
      [data-testid="stDataFrame"] {{
        border: 1px solid var(--sl-border) !important;
        border-radius: 8px !important;
        overflow: hidden;
      }}

      /* Dividers */
      hr {{
        border-color: var(--sl-border) !important;
      }}

      /* Subtle expander styling */
      [data-testid="stExpander"] {{
        background: var(--sl-surface) !important;
        border: 1px solid var(--sl-border) !important;
        border-radius: 8px !important;
      }}

      /* Hide distracting default footer */
      footer {{
        visibility: hidden;
      }}
    </style>
    """
    clean_css = "\n".join(line.strip() for line in css.splitlines() if line.strip())
    st.markdown(clean_css, unsafe_allow_html=True)


def render_page_header(
    section: str,
    title: str,
    subtitle: str,
    context_text: str = "",
    breadcrumb_prefix: str = "SurplusLink",
) -> None:
    """Render a clean workspace header with breadcrumb, headline, and operating context."""
    right_html = (
        f'<div class="sl-header-context">{html.escape(context_text)}</div>'
        if context_text
        else ""
    )
    markup = (
        '<div class="sl-page-header">'
        "<div>"
        f'<div class="sl-breadcrumb">{html.escape(breadcrumb_prefix)} / {html.escape(section)}</div>'
        f'<h1 class="sl-page-title">{html.escape(title)}</h1>'
        f'<div class="sl-page-sub">{html.escape(subtitle)}</div>'
        "</div>"
        f"{right_html}"
        "</div>"
    )
    st.markdown(markup, unsafe_allow_html=True)


def render_kpi_grid(items: list[dict[str, str]]) -> None:
    """Render a flat single-elevation KPI grid with tabular numerals."""
    cards: list[str] = []
    for item in items:
        tone = item.get("tone", "")
        tone_cls = f" {tone}" if tone in ("positive", "warn") else ""
        sub_html = (
            f'<div class="sl-kpi-sub{tone_cls}">{html.escape(item["sub"])}</div>'
            if item.get("sub")
            else ""
        )
        cards.append(
            '<div class="sl-kpi-card">'
            f'<div class="sl-kpi-label">{html.escape(item["label"])}</div>'
            f'<div class="sl-kpi-value">{html.escape(item["value"])}</div>'
            f"{sub_html}"
            "</div>"
        )
    grid_cls = "sl-kpi-grid"
    if len(items) == 6 or len(items) == 3:
        grid_cls = "sl-kpi-grid sl-kpi-grid-3"
    elif len(items) == 4:
        grid_cls = "sl-kpi-grid sl-kpi-grid-4"
    st.markdown(f'<div class="{grid_cls}">{"".join(cards)}</div>', unsafe_allow_html=True)


def render_callout(text: str, kind: str = "info", title: str = "") -> None:
    """Render a clean hairline-bordered callout with safe bold formatting (**...**)."""
    escaped = html.escape(text)
    parts = escaped.split("**")
    formatted = "".join(
        f"<strong>{segment}</strong>" if idx % 2 == 1 else segment
        for idx, segment in enumerate(parts)
    )
    title_html = f"<strong>{html.escape(title)}: </strong>" if title else ""
    cls = f"sl-callout sl-callout-{kind}" if kind in ("info", "success", "warn", "danger") else "sl-callout"
    st.markdown(f'<div class="{cls}">{title_html}{formatted}</div>', unsafe_allow_html=True)


def render_loop_strip() -> None:
    """Render the 6-step closed-loop intelligent system strip from Slide 4."""
    steps = [
        ("01", "Perceive", "Multimodal photo or sentence intake with human FSSAI confirmation."),
        ("02", "Predict", "Logistic Regression scores NGO acceptance; weekday model forecasts volume."),
        ("03", "Decide", "Ranks verified NGOs in radius by reliability, reply speed, and vehicle."),
        ("04", "Act", "Dispatches timed 15-min priority offers, then broadcasts to all remaining NGOs."),
        ("05", "Learn", "Every accept, decline, or timeout updates NGO history and rankings live."),
        ("06", "Explain", "Plain-English ranking reasons, forecast back-tests, and 400-batch proof."),
    ]
    blocks = "".join(
        '<div class="sl-loop-step">'
        f'<div class="sl-loop-num">{num}</div>'
        f'<div class="sl-loop-name">{name}</div>'
        f'<div class="sl-loop-desc">{desc}</div>'
        "</div>"
        for num, name, desc in steps
    )
    st.markdown(f'<div class="sl-loop-grid">{blocks}</div>', unsafe_allow_html=True)


def render_activity_feed(events: list[dict[str, str]]) -> None:
    """Render emoji-free chronological activity items."""
    if not events:
        st.caption("No recent dispatch activity recorded.")
        return
    rows: list[str] = []
    for item in events:
        kind = item.get("kind", "info")
        tag = item.get("tag", "EVENT")
        tag_cls = f"sl-feed-tag-{kind}" if kind in ("success", "warning", "info") else "sl-feed-tag-info"
        rows.append(
            '<div class="sl-feed-item">'
            '<div class="sl-feed-head">'
            f'<span>{html.escape(item["timestamp"])}</span>'
            f'<span class="{tag_cls}">{html.escape(tag)}</span>'
            "</div>"
            f'<div class="sl-feed-text">{html.escape(item["text"])}</div>'
            "</div>"
        )
    st.markdown("".join(rows), unsafe_allow_html=True)


def build_altair_bar_chart(
    df: Any,
    x_col: str,
    y_col: str,
    x_title: str,
    y_title: str,
    mode: str,
    height: int = 260,
    x_sort: list[str] | None = None,
    use_secondary: bool = False,
) -> Any:
    """Build a crisp theme-matched Altair bar chart for Light or Dark mode."""
    import altair as alt

    t = get_theme(mode)
    bar_color = t["chart_secondary"] if use_secondary else t["chart_primary"]
    x_encoding = (
        alt.X(f"{x_col}:N", title=x_title, sort=x_sort, axis=alt.Axis(labelAngle=-30 if len(df) > 8 else 0))
        if x_sort is not None
        else alt.X(f"{x_col}:N", title=x_title, axis=alt.Axis(labelAngle=-35 if len(df) > 8 else 0))
    )

    chart = (
        alt.Chart(df)
        .mark_bar(color=bar_color, cornerRadiusTopLeft=3, cornerRadiusTopRight=3)
        .encode(
            x=x_encoding,
            y=alt.Y(f"{y_col}:Q", title=y_title),
            tooltip=[x_col, y_col],
        )
        .properties(height=height)
        .configure(background="transparent")
        .configure_view(stroke=t["border"])
        .configure_axis(
            gridColor=t["chart_grid"],
            domainColor=t["border_strong"],
            tickColor=t["border_strong"],
            labelColor=t["chart_axis"],
            titleColor=t["text_secondary"],
            labelFont="JetBrains Mono, monospace",
            titleFont="DM Sans, sans-serif",
            labelFontSize=11,
            titleFontSize=12,
        )
    )
    return chart

"""Dual-theme design system (Light: Pure White/Charcoal/Emerald; Dark: Deep Slate/Steel Blue/Warm Amber),
theme-synchronized HTML data tables, and Altair chart builders for SurplusLink.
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
        "bg_input": "#FFFFFF",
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
        "bg_input": "#172033",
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
    """Inject complete Light/Dark CSS tokens covering every Streamlit widget, popover, input, button, and table."""
    t = get_theme(mode)
    is_dark = mode == "dark"
    accent_highlight = "#38BDF8" if is_dark else t["accent"]
    color_scheme = "dark" if is_dark else "light"

    css = f"""
    <style>
      @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&family=Plus+Jakarta+Sans:wght@600;700&display=swap');

      :root {{
        color-scheme: {color_scheme};
        --sl-canvas: {t['bg_canvas']};
        --sl-surface: {t['bg_surface']};
        --sl-elevated: {t['bg_elevated']};
        --sl-input: {t['bg_input']};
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

      html, body, [data-testid="stAppViewContainer"], [data-testid="stMain"], .stApp {{
        background-color: var(--sl-canvas) !important;
        color: var(--sl-ink) !important;
        color-scheme: {color_scheme};
        font-family: 'DM Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
      }}

      [data-testid="stHeader"], [data-testid="stToolbar"] {{
        background-color: var(--sl-canvas) !important;
        color: var(--sl-ink) !important;
      }}
      [data-testid="stHeader"] {{
        border-bottom: 1px solid var(--sl-border);
      }}
      [data-testid="stHeader"] button, [data-testid="stHeader"] svg {{
        color: var(--sl-ink-secondary) !important;
        fill: var(--sl-ink-secondary) !important;
      }}

      [data-testid="stSidebar"], [data-testid="stSidebarContent"] {{
        background-color: var(--sl-sidebar) !important;
        color: var(--sl-ink) !important;
      }}
      [data-testid="stSidebar"] {{
        border-right: 1px solid var(--sl-border) !important;
      }}
      [data-testid="stSidebar"] p,
      [data-testid="stSidebar"] span,
      [data-testid="stSidebar"] label,
      [data-testid="stSidebar"] small {{
        color: var(--sl-ink);
      }}
      [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{
        color: var(--sl-ink-muted) !important;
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

      [data-testid="stCaptionContainer"] p {{
        color: var(--sl-ink-muted) !important;
      }}

      code {{
        background-color: var(--sl-elevated) !important;
        color: var(--sl-accent-hi) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 4px !important;
        padding: 0.1rem 0.35rem !important;
      }}

      .sl-mono, [data-testid="stMetricValue"] {{
        font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace !important;
        font-variant-numeric: tabular-nums !important;
      }}

      /* Sidebar brand & user account lockup */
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
        border: 1px solid var(--sl-border-strong);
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

      /* Clean hairline callouts */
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

      /* Activity items */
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

      /* Theme-synchronized Data Tables (replaces white Glide canvas in Dark Mode) */
      .sl-table-wrap {{
        width: 100%;
        overflow-x: auto;
        background: var(--sl-surface);
        border: 1px solid var(--sl-border-strong);
        border-radius: 10px;
        margin: 0.5rem 0 1rem 0;
      }}
      .sl-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 0.84rem;
        color: var(--sl-ink);
        background: var(--sl-surface);
      }}
      .sl-table thead th {{
        background: var(--sl-elevated);
        color: var(--sl-ink-muted);
        font-family: 'DM Sans', sans-serif;
        font-weight: 600;
        font-size: 0.75rem;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        text-align: left;
        padding: 0.65rem 0.85rem;
        border-bottom: 1px solid var(--sl-border-strong);
        white-space: nowrap;
      }}
      .sl-table tbody td {{
        padding: 0.62rem 0.85rem;
        border-bottom: 1px solid var(--sl-border);
        color: var(--sl-ink);
        vertical-align: middle;
      }}
      .sl-table tbody tr:last-child td {{
        border-bottom: none;
      }}
      .sl-table tbody tr:hover td {{
        background: var(--sl-elevated);
      }}
      .sl-td-num {{
        font-family: 'JetBrains Mono', ui-monospace, monospace;
        font-variant-numeric: tabular-nums;
        white-space: nowrap;
      }}

      /* ALL Buttons (supports Streamlit 1.3x kind= AND Streamlit 1.4x+/1.5x stBaseButton-* testids) */
      .stButton > button,
      .stFormSubmitButton > button,
      .stDownloadButton > button,
      [data-testid="stButton"] button,
      [data-testid="stFormSubmitButton"] button,
      [data-testid="stDownloadButton"] button,
      button[data-testid="stBaseButton-secondary"],
      button[data-testid="stBaseButton-secondaryFormSubmit"],
      button[data-testid="baseButton-secondary"],
      button[data-testid="baseButton-secondaryFormSubmit"],
      [data-testid="stFileUploaderDropzone"] button {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
        font-family: 'DM Sans', sans-serif !important;
        font-weight: 500 !important;
        font-size: 0.86rem !important;
        padding: 0.45rem 0.95rem !important;
        transition: background-color 150ms ease, border-color 150ms ease !important;
      }}
      .stButton > button p,
      .stFormSubmitButton > button p,
      .stDownloadButton > button p,
      [data-testid="stButton"] button p,
      [data-testid="stFormSubmitButton"] button p,
      [data-testid="stFileUploaderDropzone"] button p {{
        color: var(--sl-ink) !important;
      }}
      .stButton > button:hover,
      .stFormSubmitButton > button:hover,
      .stDownloadButton > button:hover,
      [data-testid="stButton"] button:hover,
      [data-testid="stFormSubmitButton"] button:hover,
      button[data-testid="stBaseButton-secondary"]:hover,
      button[data-testid="stBaseButton-secondaryFormSubmit"]:hover,
      [data-testid="stFileUploaderDropzone"] button:hover {{
        background-color: var(--sl-elevated) !important;
        border-color: var(--sl-accent-hi) !important;
        color: var(--sl-ink) !important;
      }}
      .stButton > button[kind="primary"],
      .stFormSubmitButton > button[kind="primary"],
      button[data-testid="stBaseButton-primary"],
      button[data-testid="stBaseButton-primaryFormSubmit"],
      button[data-testid="baseButton-primary"],
      button[data-testid="baseButton-primaryFormSubmit"] {{
        background-color: var(--sl-accent) !important;
        color: var(--sl-accent-text) !important;
        border: 1px solid var(--sl-accent) !important;
      }}
      .stButton > button[kind="primary"] p,
      .stFormSubmitButton > button[kind="primary"] p,
      button[data-testid="stBaseButton-primary"] p,
      button[data-testid="stBaseButton-primaryFormSubmit"] p,
      button[data-testid="baseButton-primary"] p,
      button[data-testid="baseButton-primaryFormSubmit"] p {{
        color: var(--sl-accent-text) !important;
      }}
      .stButton > button[kind="primary"]:hover,
      .stFormSubmitButton > button[kind="primary"]:hover,
      button[data-testid="stBaseButton-primary"]:hover,
      button[data-testid="stBaseButton-primaryFormSubmit"]:hover,
      button[data-testid="baseButton-primary"]:hover,
      button[data-testid="baseButton-primaryFormSubmit"]:hover {{
        background-color: var(--sl-accent-hover) !important;
        border-color: var(--sl-accent-hover) !important;
      }}
      button:disabled {{
        opacity: 0.55 !important;
      }}

      /* Form inputs, textareas, password boxes, number steppers */
      [data-testid="stTextInputRootElement"],
      [data-testid="stNumberInputContainer"],
      [data-baseweb="input"],
      [data-baseweb="base-input"],
      [data-baseweb="textarea"] {{
        background-color: var(--sl-input) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
        color: var(--sl-ink) !important;
      }}
      [data-baseweb="input"] > div,
      [data-baseweb="base-input"] > div,
      [data-baseweb="textarea"] > div {{
        background-color: var(--sl-input) !important;
        color: var(--sl-ink) !important;
      }}
      [data-baseweb="input"]:focus-within,
      [data-baseweb="textarea"]:focus-within,
      [data-baseweb="select"] > div:focus-within {{
        background-color: var(--sl-input) !important;
        border-color: var(--sl-accent-hi) !important;
        box-shadow: 0 0 0 1px var(--sl-accent-hi) !important;
      }}
      .stTextInput input,
      .stTextArea textarea,
      .stNumberInput input {{
        background-color: var(--sl-input) !important;
        color: var(--sl-ink) !important;
        -webkit-text-fill-color: var(--sl-ink) !important;
        caret-color: var(--sl-ink) !important;
      }}
      .stTextInput input::placeholder,
      .stTextArea textarea::placeholder,
      .stNumberInput input::placeholder {{
        color: var(--sl-ink-muted) !important;
        -webkit-text-fill-color: var(--sl-ink-muted) !important;
        opacity: 1 !important;
      }}
      [data-testid="InputInstructions"] {{
        color: var(--sl-ink-muted) !important;
      }}
      [data-testid="stNumberInputStepUp"],
      [data-testid="stNumberInputStepDown"],
      [data-baseweb="input"] button,
      [data-testid="stTextInputRootElement"] button {{
        background-color: var(--sl-elevated) !important;
        color: var(--sl-ink) !important;
        border-color: var(--sl-border-strong) !important;
      }}
      [data-testid="stNumberInputStepUp"] svg,
      [data-testid="stNumberInputStepDown"] svg,
      [data-baseweb="input"] button svg,
      [data-baseweb="select"] svg {{
        fill: var(--sl-ink-secondary) !important;
        color: var(--sl-ink-secondary) !important;
      }}

      /* Selectboxes & BaseWeb Portal Dropdown Lists (fixes white dropdown boxes & lists in Dark Mode) */
      [data-testid="stSelectbox"] [data-baseweb="select"] > div,
      [data-baseweb="select"] > div {{
        background-color: var(--sl-input) !important;
        color: var(--sl-ink) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
      }}
      [data-baseweb="select"] > div > div {{
        background-color: transparent !important;
      }}
      [data-baseweb="select"] span,
      [data-baseweb="select"] div,
      [data-baseweb="select"] input {{
        color: var(--sl-ink) !important;
        -webkit-text-fill-color: var(--sl-ink) !important;
      }}
      [data-baseweb="popover"],
      [data-baseweb="popover"] > div,
      [data-baseweb="menu"],
      [data-testid="stSelectboxVirtualDropdown"],
      [data-testid="stSelectboxVirtualDropdown"] > div,
      [data-testid="stSelectboxVirtualDropdownEmpty"],
      ul[role="listbox"],
      div[role="listbox"] {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
        border-color: var(--sl-border-strong) !important;
      }}
      [data-baseweb="popover"] > div {{
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
        overflow: hidden;
      }}
      [data-baseweb="menu"] li,
      [data-testid="stSelectboxVirtualDropdown"] li,
      li[role="option"],
      [role="option"] {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
      }}
      [role="option"] div,
      [role="option"] span {{
        color: inherit !important;
        background-color: transparent !important;
      }}
      [data-baseweb="menu"] li:hover,
      [data-testid="stSelectboxVirtualDropdown"] li:hover,
      li[role="option"]:hover,
      li[role="option"][aria-selected="true"],
      [role="option"]:hover,
      [role="option"][aria-selected="true"] {{
        background-color: var(--sl-elevated) !important;
        color: var(--sl-accent-hi) !important;
      }}

      /* File uploader dropzone & uploaded file chips */
      [data-testid="stFileUploaderDropzone"] {{
        background-color: var(--sl-input) !important;
        border: 1px dashed var(--sl-border-strong) !important;
        border-radius: 8px !important;
        color: var(--sl-ink) !important;
      }}
      [data-testid="stFileUploaderDropzone"] span,
      [data-testid="stFileUploaderDropzone"] small,
      [data-testid="stFileUploaderDropzone"] div,
      [data-testid="stFileUploaderFile"],
      [data-testid="stFileUploaderFileName"] {{
        color: var(--sl-ink-secondary) !important;
      }}
      [data-testid="stFileUploaderFile"] {{
        background-color: var(--sl-surface) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
        padding: 0.35rem 0.6rem !important;
      }}

      /* Forms & Expanders */
      [data-testid="stForm"] {{
        background-color: var(--sl-surface) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 10px !important;
        padding: 1.25rem !important;
      }}
      [data-testid="stExpander"],
      [data-testid="stExpander"] details {{
        background-color: var(--sl-surface) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
        color: var(--sl-ink) !important;
      }}
      [data-testid="stExpander"] summary {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
        border-radius: 8px !important;
      }}
      [data-testid="stExpander"] summary:hover {{
        background-color: var(--sl-elevated) !important;
      }}
      [data-testid="stExpander"] summary p,
      [data-testid="stExpander"] summary span,
      [data-testid="stExpander"] summary svg {{
        color: var(--sl-ink) !important;
        fill: var(--sl-ink) !important;
      }}
      [data-testid="stExpanderDetails"] {{
        background-color: var(--sl-surface) !important;
        color: var(--sl-ink) !important;
      }}

      /* Radios, checkboxes & sliders */
      .stRadio label, .stRadio label p,
      .stCheckbox label, .stCheckbox label p,
      .stSelectbox label, .stTextInput label, .stTextArea label, .stNumberInput label, .stSlider label {{
        color: var(--sl-ink) !important;
      }}
      [data-baseweb="checkbox"] > span:first-child {{
        background-color: var(--sl-input) !important;
        border-color: var(--sl-border-strong) !important;
      }}
      [data-baseweb="checkbox"] input:checked + span,
      [data-baseweb="checkbox"] > span[aria-checked="true"] {{
        background-color: var(--sl-accent) !important;
        border-color: var(--sl-accent) !important;
      }}
      [data-baseweb="radio"] > div:first-child {{
        background-color: var(--sl-input) !important;
        border-color: var(--sl-border-strong) !important;
      }}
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
      [data-testid="stSlider"] [data-testid="stTickBarMin"],
      [data-testid="stSlider"] [data-testid="stTickBarMax"],
      [data-testid="stSliderThumbValue"] {{
        color: var(--sl-ink-secondary) !important;
      }}

      /* Altair / Vega-Lite chart containers & hover tooltips */
      [data-testid="stVegaLiteChart"] {{
        background-color: var(--sl-surface) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 10px !important;
        padding: 0.75rem 0.6rem 0.25rem 0.6rem !important;
      }}
      #vg-tooltip-element {{
        background-color: var(--sl-elevated) !important;
        color: var(--sl-ink) !important;
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 6px !important;
        box-shadow: 0 6px 18px rgba(0, 0, 0, 0.25) !important;
      }}
      #vg-tooltip-element td.key {{
        color: var(--sl-ink-muted) !important;
      }}
      #vg-tooltip-element td.value {{
        color: var(--sl-ink) !important;
      }}

      /* Fallback styling if native stDataFrame is used */
      [data-testid="stDataFrame"] {{
        border: 1px solid var(--sl-border-strong) !important;
        border-radius: 8px !important;
        overflow: hidden;
      }}

      hr {{
        border-color: var(--sl-border) !important;
      }}

      /* WhatsApp 1-tap dispatch link button */
      .sl-wa-btn {{
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 0.45rem;
        width: 100%;
        min-height: 44px;
        padding: 0.55rem 0.9rem;
        border-radius: 8px;
        background: {'#065F46' if is_dark else '#047857'};
        border: 1px solid {'#10B981' if is_dark else '#047857'};
        color: #FFFFFF !important;
        text-decoration: none !important;
        font-family: 'DM Sans', sans-serif;
        font-weight: 600;
        font-size: 0.85rem;
        text-align: center;
        box-sizing: border-box;
        transition: opacity 150ms ease, transform 120ms ease;
      }}
      .sl-wa-btn:hover {{
        opacity: 0.92;
        color: #FFFFFF !important;
      }}

      /* Mobile-first touch ergonomics (>=44px hitboxes, 48px primary CTAs, compact mobile chrome) */
      .stButton > button,
      .stFormSubmitButton > button,
      .stDownloadButton > button {{
        min-height: 44px !important;
      }}
      .stButton > button[kind="primary"],
      .stFormSubmitButton > button[kind="primary"],
      button[data-testid="stBaseButton-primary"],
      button[data-testid="stBaseButton-primaryFormSubmit"] {{
        min-height: 48px !important;
        font-weight: 600 !important;
      }}
      [data-testid="stHeader"] {{
        max-height: 15vh;
      }}
      @media (max-width: 768px) {{
        .block-container {{
          padding-top: 2.75rem !important;
          padding-left: 0.85rem !important;
          padding-right: 0.85rem !important;
          padding-bottom: 2.25rem !important;
        }}
        .sl-page-header {{
          flex-direction: column;
          align-items: flex-start;
          gap: 0.45rem;
          padding-bottom: 0.9rem;
          margin-bottom: 1rem;
        }}
        .sl-page-title {{
          font-size: 1.38rem !important;
        }}
        .sl-header-context {{
          text-align: left;
          font-size: 0.72rem;
        }}
        .sl-kpi-value {{
          font-size: 1.25rem;
        }}
        .sl-table-wrap {{
          -webkit-overflow-scrolling: touch;
        }}
        [data-testid="stHorizontalBlock"] {{
          flex-wrap: wrap !important;
          gap: 0.55rem !important;
        }}
        [data-testid="stSidebar"] .stRadio label {{
          min-height: 44px;
          display: flex;
          align-items: center;
        }}
      }}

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


def render_styled_table(data: Any, empty_message: str = "No records to display.") -> None:
    """Render a clean, XSS-safe HTML table that synchronizes natively with Light and Dark CSS tokens."""
    if data is None:
        st.caption(empty_message)
        return

    if hasattr(data, "to_dict") and hasattr(data, "columns"):
        if len(data) == 0:
            st.caption(empty_message)
            return
        columns = [str(c) for c in data.columns]
        rows = data.to_dict(orient="records")
    elif isinstance(data, list):
        if not data:
            st.caption(empty_message)
            return
        columns = [str(k) for k in data[0].keys()]
        rows = data
    else:
        st.caption(empty_message)
        return

    th_html = "".join(f"<th>{html.escape(col)}</th>" for col in columns)
    body_rows: list[str] = []
    for row in rows:
        cells: list[str] = []
        for col in columns:
            raw_val = row.get(col, "")
            is_num = isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool)
            val_str = "—" if raw_val is None or raw_val == "" else str(raw_val)
            cls = ' class="sl-td-num"' if (is_num or val_str.startswith("#") or val_str.endswith("%") or val_str.endswith(" km")) else ""
            cells.append(f"<td{cls}>{html.escape(val_str)}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")

    table_html = (
        '<div class="sl-table-wrap">'
        '<table class="sl-table">'
        f"<thead><tr>{th_html}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
        "</div>"
    )
    st.markdown(table_html, unsafe_allow_html=True)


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
        .configure(background=t["bg_surface"])
        .configure_view(fill=t["bg_surface"], stroke=t["border"])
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


def render_whatsapp_link_button(url: str, label: str = "Send WhatsApp Dispatch") -> None:
    """Render a zero-cost 1-tap WhatsApp click-to-chat dispatch button with safe URL escaping."""
    safe_url = str(url or "").strip()
    if not safe_url.startswith("https://wa.me/"):
        return
    st.markdown(
        f'<a class="sl-wa-btn" href="{html.escape(safe_url, quote=True)}" '
        f'target="_blank" rel="noopener noreferrer">{html.escape(label)}</a>',
        unsafe_allow_html=True,
    )


def render_pwa_install_and_offline_widget(theme_mode: str = "light") -> None:
    """Inject PWA manifest/service-worker registration, live offline status banner, and 1-tap Install App prompt."""
    import streamlit.components.v1 as components

    t = get_theme(theme_mode)
    is_dark = theme_mode == "dark"
    widget_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<style>
  html, body {{
    margin: 0;
    padding: 0;
    background: transparent;
    color: {t["text_primary"]};
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  }}
  .sl-pwa-box {{
    background: {t["bg_elevated"]};
    border: 1px solid {t["border_strong"]};
    border-radius: 8px;
    padding: 10px 11px;
    font-size: 12px;
  }}
  .sl-pwa-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
  }}
  .sl-pwa-title {{
    font-weight: 700;
    font-size: 12px;
    color: {t["text_primary"]};
  }}
  .sl-pwa-state {{
    font-family: ui-monospace, SFMono-Regular, monospace;
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 6px;
    border-radius: 4px;
    background: {t["accent_soft"]};
    color: {"#38BDF8" if is_dark else t["accent"]};
    border: 1px solid {t["accent_border"]};
  }}
  .sl-pwa-state.offline {{
    background: {t["warn_soft"]};
    color: {t["warn_text"]};
    border-color: {t["warn_border"]};
  }}
  .sl-pwa-note {{
    color: {t["text_muted"]};
    font-size: 11px;
    line-height: 1.4;
    margin-bottom: 8px;
  }}
  .sl-pwa-btn {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 100%;
    min-height: 36px;
    padding: 6px 10px;
    border-radius: 7px;
    border: 1px solid {t["accent"]};
    background: {t["accent"]};
    color: #FFFFFF;
    font-weight: 600;
    font-size: 12px;
    cursor: pointer;
    text-decoration: none;
    box-sizing: border-box;
  }}
  .sl-pwa-btn-secondary {{
    background: {t["bg_surface"]};
    color: {t["text_primary"]};
    border-color: {t["border_strong"]};
  }}
</style>
</head>
<body>
<div class="sl-pwa-box">
  <div class="sl-pwa-head">
    <span class="sl-pwa-title">Mobile PWA Shell</span>
    <span class="sl-pwa-state" id="pwa-net">ONLINE</span>
  </div>
  <div class="sl-pwa-note" id="pwa-note">Installable mobile app with offline fallback &amp; GPS support.</div>
  <button type="button" class="sl-pwa-btn" id="pwa-install-btn" style="display:none;">Install SurplusLink App</button>
  <a class="sl-pwa-btn sl-pwa-btn-secondary" id="pwa-shell-link" href="/app/static/pwa.html" target="_blank" rel="noopener noreferrer">Open Mobile App Installer</a>
</div>
<script>
(function() {{
  const netBadge = document.getElementById("pwa-net");
  const noteEl = document.getElementById("pwa-note");
  const installBtn = document.getElementById("pwa-install-btn");
  const shellLink = document.getElementById("pwa-shell-link");

  function syncNet() {{
    const online = navigator.onLine !== false;
    netBadge.textContent = online ? "ONLINE" : "OFFLINE";
    netBadge.classList.toggle("offline", !online);
    if (!online) {{
      noteEl.textContent = "Connection lost. Reconnect to sync live Mysuru dispatches.";
    }}
  }}
  window.addEventListener("online", syncNet);
  window.addEventListener("offline", syncNet);
  syncNet();

  // Inject manifest & apple-touch-icon into top Streamlit document when same-origin
  try {{
    const doc = window.parent && window.parent.document ? window.parent.document : document;
    if (doc && doc.head) {{
      if (!doc.querySelector('link[rel="manifest"]')) {{
        const mf = doc.createElement("link");
        mf.rel = "manifest";
        mf.href = "/app/static/manifest.webmanifest";
        doc.head.appendChild(mf);
      }}
      if (!doc.querySelector('link[rel="apple-touch-icon"]')) {{
        const apple = doc.createElement("link");
        apple.rel = "apple-touch-icon";
        apple.href = "/app/static/icons/apple-touch-icon.png";
        doc.head.appendChild(apple);
      }}
      if (!doc.querySelector('meta[name="theme-color"]')) {{
        const tc = doc.createElement("meta");
        tc.name = "theme-color";
        tc.content = "#059669";
        doc.head.appendChild(tc);
      }}
    }}
    const nav = (window.parent && window.parent.navigator) ? window.parent.navigator : navigator;
    if (nav && "serviceWorker" in nav) {{
      nav.serviceWorker.register("/app/static/sw.js", {{ scope: "/app/static/" }}).catch(function() {{}});
    }}
  }} catch (_err) {{}}

  let deferredPrompt = null;
  function bindInstall(targetWin) {{
    if (!targetWin) return;
    targetWin.addEventListener("beforeinstallprompt", function(ev) {{
      ev.preventDefault();
      deferredPrompt = ev;
      installBtn.style.display = "inline-flex";
      shellLink.style.display = "none";
      noteEl.textContent = "Ready to install on your home screen.";
    }});
  }}
  bindInstall(window);
  try {{ bindInstall(window.parent); }} catch (_e) {{}}

  installBtn.addEventListener("click", function() {{
    if (!deferredPrompt) return;
    deferredPrompt.prompt();
    deferredPrompt.userChoice.then(function(choice) {{
      if (choice && choice.outcome === "accepted") {{
        noteEl.textContent = "SurplusLink installed on this device.";
        installBtn.style.display = "none";
      }}
      deferredPrompt = null;
    }});
  }});

  const isIos = /iphone|ipad|ipod/i.test(navigator.userAgent || "");
  if (isIos) {{
    noteEl.textContent = "iOS: Tap Share -> Add to Home Screen or open the mobile installer.";
  }}
}})();
</script>
</body>
</html>"""
    components.html(widget_html, height=132, scrolling=False)


def render_browser_voice_dictation_widget(theme_mode: str = "light") -> None:
    """Render the zero-cost in-browser Web Speech API live dictation control (English, Kannada, Hindi)."""
    import streamlit.components.v1 as components
    from intake_ai import build_browser_voice_dictation_html

    widget_html = build_browser_voice_dictation_html(theme_mode=theme_mode)
    components.html(widget_html, height=204, scrolling=False)



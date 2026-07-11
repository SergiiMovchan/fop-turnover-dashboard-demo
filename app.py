import base64
import hashlib
import json
import math
import os
from datetime import date, datetime, timedelta

import secrets
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from cryptography.fernet import Fernet
from dotenv import load_dotenv

from finmap_client import Account, AuthenticationError, FinMapAPIError, FinMapClient
from forecast import THRESHOLD_FALLBACK, FOPStats, build_category_pivot, build_monthly_pivot, compute_fop_stats, compute_forecast_date, compute_rolling_avg, compute_rolling_avg_hours

load_dotenv()

BASE_URL = os.getenv("FINMAP_BASE_URL", "https://api.finmap.online")
FOP_CONFIG_PATH = os.getenv("FOP_CONFIG_PATH", "fop_config.json")
COOKIE_NAME = "finmap_api_key"
# Demo mode: serve synthetic data, no FinMap API key required (DEMO_MODE=1)
DEMO_MODE = os.getenv("DEMO_MODE", "").lower() in ("1", "true", "yes")

# ── Cookie encryption ─────────────────────────────────────────────────────────

def _get_fernet() -> Fernet:
    secret = os.getenv("COOKIE_SECRET")
    if not secret:
        secret = base64.urlsafe_b64encode(os.urandom(32)).decode()
        # Write to whichever .env was loaded (client-specific or root fallback)
        fop_config_path = os.getenv("FOP_CONFIG_PATH", "")
        if fop_config_path:
            env_path = os.path.join(os.path.dirname(fop_config_path), ".env")
        else:
            env_path = os.path.join(os.path.dirname(__file__), ".env")
        with open(env_path, "a", encoding="utf-8") as f:
            f.write(f"COOKIE_SECRET={secret}\n")
        load_dotenv(env_path, override=True)
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)

def _encrypt(value: str) -> str:
    return _get_fernet().encrypt(value.encode()).decode()

def _decrypt(token: str) -> str | None:
    try:
        return _get_fernet().decrypt(token.encode()).decode()
    except Exception:
        return None

def _keys_dir() -> str:
    """Directory where per-token encrypted keys are stored."""
    d = os.path.join(os.path.dirname(__file__), ".keys")
    os.makedirs(d, exist_ok=True)
    return d

def _token_path(token: str) -> str:
    safe = hashlib.sha256(token.encode()).hexdigest()
    return os.path.join(_keys_dir(), safe)

def get_api_key_from_cookie() -> str:
    if "api_key" in st.session_state:
        return st.session_state["api_key"]
    token = st.query_params.get("t", "")
    if not token:
        return ""
    path = _token_path(token)
    if not os.path.exists(path):
        return ""
    try:
        encrypted = open(path).read().strip()
        key = _decrypt(encrypted) or ""
    except Exception:
        key = ""
    if key:
        st.session_state["api_key"] = key
    return key

def save_api_key_to_cookie(api_key: str):
    token = st.query_params.get("t", "")
    if not token:
        token = secrets.token_urlsafe(24)
        st.query_params["t"] = token
    encrypted = _encrypt(api_key)
    with open(_token_path(token), "w") as f:
        f.write(encrypted)
    st.session_state["api_key"] = api_key


def get_year_thresholds(config: dict, year: int) -> tuple[float, float]:
    """Return (hard_threshold, soft_threshold) for the given year from config."""
    year_cfg = config.get("thresholds", {}).get(str(year))
    if year_cfg:
        return float(year_cfg["hard"]), float(year_cfg["soft"])
    return THRESHOLD_FALLBACK, THRESHOLD_FALLBACK * 0.974

st.set_page_config(page_title="FinMap FOP Dashboard", layout="wide", initial_sidebar_state="expanded")

st.markdown("""
<style>
    #MainMenu,
    header[data-testid="stHeader"],
    [data-testid="stDecoration"],
    [data-testid="stToolbar"] { display: none !important; height: 0 !important; min-height: 0 !important; }
    [data-testid="collapsedControl"],
    [data-testid="stSidebarCollapseButton"] { display: none !important; }
    [data-testid="stMain"] { padding-top: 0 !important; }
    .block-container { padding-top: 0.5rem !important; padding-bottom: 1rem !important; }
    section[data-testid="stSidebar"] { padding-top: 0 !important; }
    section[data-testid="stSidebar"] > div:first-child { padding-top: 0.5rem !important; margin-top: 0 !important; }
    section[data-testid="stSidebar"] > div { padding-top: 0 !important; }
    .metric-label { font-size: 11px; color: #a6adc8; text-transform: uppercase; letter-spacing: 0.05em; }
    .metric-value { font-size: 22px; font-weight: 700; margin: 2px 0 12px; }
    [data-testid="stProgress"] > div > div { border-radius: 4px; }
    section[data-testid="stSidebar"] button {
        background: transparent !important;
        background-color: transparent !important;
        border: none !important;
        outline: none !important;
        box-shadow: none !important;
        padding: 2px 6px !important;
        min-height: unset !important;
        font-size: 17px !important;
        color: inherit !important;
        line-height: 1 !important;
    }
    section[data-testid="stSidebar"] button:hover {
        background: rgba(128,128,128,0.15) !important;
        background-color: rgba(128,128,128,0.15) !important;
        border: none !important;
        border-radius: 4px !important;
    }
</style>
<script>
(function(){for(var k in localStorage){if(k.indexOf("sidebar")>-1||k.indexOf("Sidebar")>-1)localStorage.removeItem(k);}})();
</script>
""", unsafe_allow_html=True)

# ── Print module ──────────────────────────────────────────────────────────────
# CSS:  hides sidebar/chrome, hides chart iframes, shows PNG snapshots instead.
# JS:   onload on a 1×1 GIF fires in the main-document context (inline handlers
#       execute via the browser DOM, unlike <script> tags which React blocks).
#       Captures each Plotly iframe as PNG; swaps it in on onbeforeprint and
#       removes it on onafterprint so the interactive chart is restored after.
st.markdown("""
<style>
    /* Screen: snapshot images are invisible */
    .fm-chart-snap { display: none; }

    @media print {
        /* 0 ── Universal font override */
        * { font-family: Arial, sans-serif !important; }

        /* 1 ── Sidebar */
        [data-testid="stSidebar"],
        [data-testid="stSidebarNav"],
        [data-testid="collapsedControl"] {
            display: none !important;
            width: 0 !important;
        }

        /* 2 ── Main content: remove sidebar offset, go full width */
        [data-testid="stMain"] {
            margin-left: 0 !important;
            width: 100% !important;
            padding-left: 0 !important;
        }
        .block-container {
            max-width: 100% !important;
            padding: 1rem !important;
        }

        /* 3 ── Streamlit chrome */
        [data-testid="stToolbar"],
        [data-testid="stHeader"],
        [data-testid="stDecoration"],
        header, footer {
            display: none !important;
        }

        /* 4 ── Chart iframes
           Hiding iframes prevents the ghost white rectangle Chrome places at
           the iframe's original screen coordinates in the generated PDF.
           The JS below inserts a .fm-chart-snap PNG image in their place. */
        iframe {
            display: none !important;
            height: 0 !important;
            overflow: hidden !important;
        }
        .fm-chart-snap {
            display: block !important;
            width: 100%;
            max-width: 100%;
            page-break-inside: avoid;
        }

        /* 5 ── Interactive controls below the chart */
        [data-testid="stCheckbox"],
        [data-testid="stButton"],
        [data-testid="stCaptionContainer"] {
            display: none !important;
        }
    }
</style>
<div style="position:fixed;top:-9999px;left:-9999px;width:0;height:0;overflow:hidden">
<img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
     style="width:0;height:0"
     onload="(function(w,d){
  if(w._fmPS)return;
  w._fmPS=true;
  var snaps=[];
  function capture(){
    snaps=[];
    d.querySelectorAll('iframe').forEach(function(fr){
      try{
        var fw=fr.contentWindow;
        if(!fw||!fw.Plotly)return;
        var gd=fr.contentDocument&&fr.contentDocument.querySelector('.js-plotly-plot');
        if(!gd)return;
        var pw=Math.max(fr.offsetWidth,720);
        var ph=Math.max(fr.offsetHeight,420);
        fw.Plotly.toImage(gd,{format:'png',width:pw,height:ph})
          .then(function(url){snaps.push({fr:fr,url:url});});
      }catch(e){}
    });
  }
  w.onbeforeprint=function(){
    snaps.forEach(function(s){
      var img=d.createElement('img');
      img.className='fm-chart-snap';
      img.src=s.url;
      img.style.width='100%';
      var wrap=s.fr.closest('[data-testid=stPlotlyChart]')||s.fr.parentNode;
      if(wrap)wrap.insertBefore(img,wrap.firstChild);
    });
  };
  w.onafterprint=function(){
    d.querySelectorAll('.fm-chart-snap').forEach(function(img){img.remove();});
  };
  setTimeout(capture,2500);
  setInterval(capture,30000);
})(window,document)">
</div>
""", unsafe_allow_html=True)

CHART_COLORS = ["#89b4fa", "#a6e3a1", "#fab387", "#f38ba8", "#cba6f7",
                "#f9e2af", "#94e2d5", "#89dceb", "#b4befe", "#eba0ac"]


# ── Data loading ──────────────────────────────────────────────────────────────

@st.cache_data(show_spinner=False)
def load_accounts(api_key: str) -> list[Account]:
    if DEMO_MODE:
        from demo_data import get_demo_accounts
        return get_demo_accounts()
    with FinMapClient(api_key, BASE_URL) as client:
        return client.get_accounts()


@st.cache_data(show_spinner=False)
def load_operations(api_key: str, account_ids: tuple[str, ...], year: int):
    if DEMO_MODE:
        from demo_data import get_demo_operations
        return get_demo_operations(account_ids, year)
    from zoneinfo import ZoneInfo
    _KYIV = ZoneInfo("Europe/Kyiv")
    date_from = datetime(year, 1, 1, tzinfo=_KYIV)
    date_to = datetime.now(_KYIV)
    with FinMapClient(api_key, BASE_URL) as client:
        return client.get_income_operations(list(account_ids), date_from, date_to)


# ── FOP config ────────────────────────────────────────────────────────────────

def _group_accounts_by_prefix(accounts: list[Account]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for acc in accounts:
        prefix = acc.label.split(" - ")[0].strip()
        groups.setdefault(prefix, []).append(acc.id)
    return groups


def load_fop_config(accounts: list[Account]) -> tuple[dict, list[str]]:
    """Returns (config, notices) where notices is a list of strings to show the user."""
    if DEMO_MODE:
        from demo_data import get_demo_fop_config
        return get_demo_fop_config(), []
    if not os.path.exists(FOP_CONFIG_PATH):
        groups = _group_accounts_by_prefix(accounts)
        config = {
            "fops": [
                {"name": prefix, "account_ids": ids}
                for prefix, ids in sorted(groups.items())
            ]
        }
        with open(FOP_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        return config, [f"Auto-created {len(config['fops'])} FOP groups."]

    with open(FOP_CONFIG_PATH, encoding="utf-8") as f:
        config = json.load(f)

    known_ids = {aid for fop in config.get("fops", []) for aid in fop.get("account_ids", [])}
    new_accounts = [acc for acc in accounts if acc.id not in known_ids]

    if not new_accounts:
        return config, []

    fop_by_name = {fop["name"]: fop for fop in config["fops"]}
    added_to, created = [], []

    for acc in new_accounts:
        prefix = acc.label.split(" - ")[0].strip()
        if prefix in fop_by_name:
            fop_by_name[prefix].setdefault("account_ids", []).append(acc.id)
            added_to.append(f"«{acc.label}» → {prefix}")
        else:
            new_fop = {"name": prefix, "account_ids": [acc.id], "exclude": False, "inactive": False, "exclude_years": []}
            config["fops"].append(new_fop)
            fop_by_name[prefix] = new_fop
            created.append(f"«{prefix}»")

    with open(FOP_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)

    notices = []
    if added_to:
        notices.append("Added accounts: " + ", ".join(added_to))
    if created:
        notices.append("Created new FOPs: " + ", ".join(created))
    return config, notices


# ── Sidebar ───────────────────────────────────────────────────────────────────

def _save_fop_config(config: dict):
    with open(FOP_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)


def render_sidebar(
    accounts: list[Account],
    fops: list[dict],
    fop_config: dict,
    all_stats: list[FOPStats],
    acc_label: dict[str, str],
    threshold: float,
    soft_threshold: float,
):
    stats_by_name = {s.name: s for s in all_stats}
    acc_balance = {a.id: (a.balance, a.currency_id) for a in accounts}

    sorted_fops = sorted(fops, key=lambda f: (
        f.get("inactive", False),
        -stats_by_name.get(f["name"], FOPStats(
            f["name"], 0, threshold, threshold, 0, __import__("pandas").Series(dtype=float),
            None, None, None, False
        )).pct_used,
    ))

    with st.sidebar:
        col_title, col_refresh, col_settings_btn = st.columns([5, 0.7, 0.7], vertical_alignment="center")
        with col_title:
            st.markdown("### FinMap Dashboard")
        with col_refresh:
            if st.button("🔄", help="Refresh data"):
                st.session_state["last_loaded"] = datetime.now()
                st.cache_data.clear()
                st.rerun()
        with col_settings_btn:
            show_settings = st.session_state.get("show_settings", False)
            if st.button("⚙️" if not show_settings else "✕", help="Settings"):
                st.session_state["show_settings"] = not show_settings
                st.rerun()

        last_loaded = st.session_state.get("last_loaded")
        last_loaded_str = last_loaded.strftime("%H:%M:%S") if last_loaded else "—"

        _today = date.today()
        _days_elapsed = (_today - date(_today.year, 1, 1)).days + 1
        _inactive_set = {f["name"] for f in fops if f.get("inactive", False)}
        _total_projected = sum(
            s.total_ytd if s.name in _inactive_set
            else s.total_ytd / _days_elapsed * 365
            for s in all_stats
        )
        _fops_needed = math.ceil(_total_projected / soft_threshold)
        _total_balance = sum(b for b, cur in acc_balance.values() if cur == "UAH")

        st.markdown(
            f'<p style="font-size:12px;color:#888;margin:0;line-height:1.7">'
            f'FOPs: {len(all_stats)} • Accounts: {len(accounts)}<br>'
            f'Limit {_today.year}: ₴{threshold:,.0f}<br>'
            f'FOPs needed/year: ~{_fops_needed}<br>'
            f'Account balance: ₴{_total_balance:,.0f}<br>'
            f'Data refreshed at {last_loaded_str}</p>',
            unsafe_allow_html=True,
        )

        if st.session_state.get("show_settings", False):
            st.caption("**FOP settings** (inactive / single-tax group)")
            current_inactive = {f["name"] for f in fops if f.get("inactive", False)}
            for fop in fops:
                col_check, col_group = st.columns([1.6, 1])
                with col_check:
                    checked = st.checkbox(
                        fop["name"], value=fop["name"] in current_inactive,
                        key=f"inactive_{fop['name']}"
                    )
                with col_group:
                    current_group = fop.get("group", "F2")
                    new_group = st.selectbox(
                        "Group", options=["F2", "F3"],
                        index=["F2", "F3"].index(current_group),
                        key=f"group_{fop['name']}",
                        label_visibility="collapsed",
                    )

                changed = False
                if checked != (fop["name"] in current_inactive):
                    fop["inactive"] = checked
                    changed = True
                if new_group != current_group:
                    fop["group"] = new_group
                    changed = True
                if changed:
                    _save_fop_config(fop_config)
                    st.rerun()
            st.divider()
        st.divider()

        for fop in sorted_fops:
            stats = stats_by_name.get(fop["name"])
            dim = " opacity:0.5;" if fop.get("inactive") else ""

            if stats and stats.already_exceeded:
                icon = "🔴"
            elif stats and stats.pct_used >= 80:
                icon = "🟠"
            elif stats and stats.pct_used >= 50:
                icon = "🟡"
            else:
                icon = "🟢"

            def _bal_str(aid: str) -> str:
                bal, cur = acc_balance.get(aid, (0.0, "UAH"))
                return f"₴{bal:,.0f}" if cur == "UAH" else f"{bal:,.0f} {cur}"

            fop_aids = fop.get("account_ids", [])
            uah_total = sum(acc_balance.get(aid, (0.0, "UAH"))[0] for aid in fop_aids if acc_balance.get(aid, (0.0, "UAH"))[1] == "UAH")
            fop_bal_str = f"₴{uah_total:,.0f}" if fop_aids else "—"

            accounts_html = "".join(
                f'<span style="display:block;font-size:11px;color:#888;padding-left:14px">'
                f'• {acc_label.get(aid, aid[:12]+"…")} — {_bal_str(aid)}</span>'
                for aid in fop_aids
            )
            st.markdown(
                f'<div style="margin-bottom:8px;{dim}">'
                f'{icon} <b>{fop["name"]}</b> — {fop_bal_str}'
                f'{accounts_html}</div>',
                unsafe_allow_html=True,
            )


# ── FOP table ────────────────────────────────────────────────────────────────

def _fmt_forecast(d) -> str:
    return d.strftime("%d.%m.%Y") if d else "—"


def render_fop_table(all_stats: list[FOPStats], inactive_names: set[str], threshold: float, soft_threshold: float):
    from datetime import timedelta
    today = date.today()

    soft_label = f"Forecast {soft_threshold / 1_000_000:.1f}M"
    hard_label = f"Forecast {threshold / 1_000_000:.1f}M"

    sorted_stats = sorted(all_stats, key=lambda s: (s.name in inactive_names, -s.pct_used))

    rows = []
    bold_names: set[str] = set()
    for s in sorted_stats:
        avg_3d = compute_rolling_avg_hours(s.operations, hours=72)
        soft_date, _ = compute_forecast_date(s.total_ytd, s.avg_daily_7d, today, soft_threshold)

        if s.name not in inactive_names:
            for d in [soft_date, s.forecast_date]:
                if d and (d - today).days <= 30:
                    bold_names.add(s.name)
                    break

        rows.append({
            "FOP": s.name,
            "Group": s.group,
            "Turnover YTD": s.total_ytd,
            "Remaining": s.remaining,
            "Avg/day (3d)": avg_3d or 0,
            "Avg/day (7d)": compute_rolling_avg_hours(s.operations, hours=168) or 0,
            soft_label: _fmt_forecast(soft_date),
            hard_label: _fmt_forecast(s.forecast_date),
            "% of limit": s.pct_used,
        })

    df = pd.DataFrame(rows)

    # Weighted avg for daily columns: total income in window / window days (all FOPs)
    all_ops_flat = [op for s in sorted_stats for op in s.operations]
    avg_3d_total = compute_rolling_avg_hours(all_ops_flat, hours=72) or 0
    avg_7d_total = compute_rolling_avg_hours(all_ops_flat, hours=168) or 0

    sum_cols = ["Turnover YTD"]
    total_row = {
        col: (
            df[col].sum() if col in sum_cols
            else df["Remaining"].clip(lower=0).sum() if col == "Remaining"
            else avg_3d_total if col == "Avg/day (3d)"
            else avg_7d_total if col == "Avg/day (7d)"
            else ("— Total —" if col == "FOP" else "")
        )
        for col in df.columns
    }
    df_with_total = pd.concat([df, pd.DataFrame([total_row])], ignore_index=True)

    TOTAL_LABEL = "— Total —"

    def _style_row(row):
        name = row["FOP"]
        if name == TOTAL_LABEL:
            return ["background-color: #3d4049; color: white; font-weight: bold"] * len(row)
        if name in inactive_names:
            return ["background-color: #f0f0f0; color: #999"] * len(row)
        if name in bold_names:
            return ["font-weight: bold"] * len(row)
        return [""] * len(row)

    styled = df_with_total.style.apply(_style_row, axis=1).format({
        "Turnover YTD": "₴{:,.0f}",
        "Remaining": "₴{:,.0f}",
        "Avg/day (7d)": "₴{:,.0f}",
        "Avg/day (3d)": "₴{:,.0f}",
    })

    row_height = 35
    header_height = 38
    st.dataframe(
        styled,
        use_container_width=True,
        hide_index=True,
        height=header_height + row_height * len(df_with_total),
        column_config={
            "% of limit": st.column_config.ProgressColumn(
                "% of limit", min_value=0, max_value=100, format="%.1f%%"
            ),
        },
    )


# ── Charts ────────────────────────────────────────────────────────────────────

def _abbrev(name: str, max_len: int = 10) -> str:
    if len(name) <= max_len:
        return name
    space = name.rfind(" ", 0, max_len)
    if space > 3:
        return name[:space]
    return name[:max_len - 1] + "."


def _base_layout(title: str, height: int = 380) -> dict:
    return dict(
        title=dict(text=title, font_size=15, font_color="#333"),
        plot_bgcolor="white",
        paper_bgcolor="white",
        font_color="#444",
        hovermode="x unified",
        height=height,
        legend=dict(orientation="h", y=-0.18, xanchor="center", x=0.5),
        margin=dict(l=60, r=20, t=40, b=70),
        xaxis=dict(showgrid=False, tickformat="%d %b", linecolor="#ddd", tickcolor="#ddd"),
        yaxis=dict(tickformat=",.0f", gridcolor="#ebebeb"),
    )


def render_cumulative_chart(stats_list: list[FOPStats], threshold: float, soft_threshold: float, days_ahead: int = 90):
    from datetime import timedelta
    today = date.today()
    fig = go.Figure()

    for i, stats in enumerate(stats_list):
        color = CHART_COLORS[i % len(CHART_COLORS)]
        cum = stats.daily_series.cumsum()

        label = _abbrev(stats.name)

        fig.add_trace(go.Scatter(
            x=list(cum.index), y=list(cum.values),
            mode="lines", name=label,
            line=dict(color=color, width=3),
            legendgroup=stats.name,
            hovertemplate=f"{label}: ₴%{{y:,.0f}}<extra></extra>",
        ))

        if stats.avg_daily_7d and not stats.already_exceeded:
            proj_dates = [today + timedelta(days=d) for d in range(0, days_ahead + 1)]
            proj_vals = [min(stats.total_ytd + stats.avg_daily_7d * d, threshold) for d in range(0, days_ahead + 1)]
            cut = next((j for j, v in enumerate(proj_vals) if v >= threshold), len(proj_vals))
            proj_dates = proj_dates[:cut + 1]
            proj_vals = proj_vals[:cut + 1]

            fig.add_trace(go.Scatter(
                x=proj_dates, y=proj_vals,
                mode="lines", name=label,
                line=dict(color=color, width=2.5, dash="dot"),
                legendgroup=stats.name,
                showlegend=False,
                hovertemplate=f"{label}, forecast: ₴%{{y:,.0f}} (7d)<extra></extra>",
            ))

            if proj_vals[-1] >= threshold - 1:
                fig.add_annotation(
                    x=proj_dates[-1], y=threshold,
                    text=f"  {stats.name}<br>{proj_dates[-1].strftime('%d.%m')}",
                    showarrow=True, arrowhead=2, arrowcolor=color,
                    font=dict(size=10, color=color), ax=20, ay=-20,
                )

    fig.add_hline(y=threshold, line_dash="dash", line_color="#e05555", line_width=1.5,
                  annotation_text=f"Limit {threshold / 1_000_000:.2f}M",
                  annotation_position="top right", annotation_font_color="#e05555")
    fig.add_hline(y=soft_threshold, line_dash="dot", line_color="#e0a020", line_width=1.5,
                  annotation_text=f"{soft_threshold / 1_000_000:.2f}M",
                  annotation_position="bottom right", annotation_font_color="#e0a020")

    layout = _base_layout("Cumulative income + forecast (solid = actual, dotted = forecast)")
    layout["xaxis"]["range"] = [date(today.year, 1, 1), today + timedelta(days=days_ahead)]
    fig.update_layout(**layout)
    st.plotly_chart(fig, use_container_width=True)


def render_daily_bar_chart(stats_list: list[FOPStats]):
    fig = go.Figure()
    for i, stats in enumerate(stats_list):
        nonzero = stats.daily_series[stats.daily_series > 0]
        if nonzero.empty:
            continue
        fig.add_trace(go.Bar(
            x=list(nonzero.index), y=list(nonzero.values),
            name=stats.name,
            marker_color=CHART_COLORS[i % len(CHART_COLORS)],
            hovertemplate="%{x|%d.%m}: ₴%{y:,.0f}<extra>%{fullData.name}</extra>",
        ))
    fig.update_layout(**_base_layout("Daily income"), barmode="stack")
    st.plotly_chart(fig, use_container_width=True)


def render_monthly_table(stats_list: list[FOPStats]):
    df = build_monthly_pivot(stats_list)
    if df.empty:
        st.info("No data to display.")
        return
    money_cols = [c for c in df.columns if c != "Group"]
    totals = df[money_cols].sum(numeric_only=True).rename("— Total —")
    totals["Group"] = "—"
    df_with_total = pd.concat([df, totals.to_frame().T])[df.columns]

    def _style_totals(row):
        if row.name == "— Total —":
            return ["background-color: #3d4049; color: #ffffff; font-weight: 600"] * len(row)
        return [""] * len(row)

    styled = df_with_total.style.apply(_style_totals, axis=1).format({c: "₴{:,.0f}" for c in money_cols})
    row_height = 35
    header_height = 38
    st.dataframe(styled, use_container_width=True, height=header_height + row_height * len(df_with_total))


def render_recent_transactions(operations: list, acc_label: dict[str, str]):
    if not operations:
        st.info("No transactions.")
        return
    sorted_ops = sorted(operations, key=lambda op: op.date, reverse=True)[:100]
    rows = [
        {
            "Date": op.date.strftime("%d.%m.%Y %H:%M"),
            "Account": acc_label.get(op.account_id, op.account_id[:12] + "…"),
            "Category": op.category_name or "—",
            "Amount": op.sum,
        }
        for op in sorted_ops
    ]
    df = pd.DataFrame(rows)
    styled = df.style.format({"Amount": "₴{:,.0f}"})
    row_height = 35
    header_height = 38
    st.dataframe(styled, use_container_width=True, hide_index=True,
                 height=header_height + row_height * len(df))


def render_category_table(operations: list):
    df = build_category_pivot(operations)
    if df.empty:
        st.info("No data to display.")
        return

    def _style_total_row(row):
        if row.name == "— Total —":
            return ["background-color: #3d4049; color: #ffffff; font-weight: 600"] * len(row)
        if row.name == "— uncategorized —":
            return ["color: #999"] * len(row)
        return [""] * len(row)

    month_cols = [c for c in df.columns if c not in ("Total", "Avg tx")]
    fmt = {c: "₴{:,.0f}" for c in month_cols + ["Total", "Avg tx"]}
    styled = df.style.apply(_style_total_row, axis=1).format(fmt)
    row_height = 35
    header_height = 38
    st.dataframe(styled, use_container_width=True, height=header_height + row_height * len(df))


# ── Main ──────────────────────────────────────────────────────────────────────

def _render_api_key_form():
    st.markdown("## FinMap setup")
    st.markdown("Enter your API key. It is stored encrypted in your browser.")
    with st.form("api_key_form"):
        key = st.text_input("FinMap API key", type="password", placeholder="Paste your key here")
        submitted = st.form_submit_button("Save and continue")
        if submitted:
            if not key.strip():
                st.error("The key cannot be empty.")
            else:
                save_api_key_to_cookie(key.strip())
                st.success("Key saved. Reloading...")
                st.rerun()
    st.stop()


def main():
    api_key = "demo" if DEMO_MODE else get_api_key_from_cookie()
    if not api_key:
        _render_api_key_form()

    with st.spinner("Loading..."):
        try:
            accounts = load_accounts(api_key)
        except AuthenticationError:
            st.error("Authentication error. Check your API key.")
            if st.button("Change API key"):
                token = st.query_params.get("t", "")
                if token:
                    path = _token_path(token)
                    if os.path.exists(path):
                        os.remove(path)
                st.query_params.clear()
                st.session_state.pop("api_key", None)
                st.rerun()
            st.stop()
        except FinMapAPIError as e:
            st.error(f"API error {e.status_code}: {e.message}")
            st.stop()

    fop_config, notices = load_fop_config(accounts)
    for notice in notices:
        st.info(notice)
    today = date.today()
    threshold, soft_threshold = get_year_thresholds(fop_config, today.year)

    # Filter excluded FOPs and year-specific exclusions
    fops = [
        f for f in fop_config.get("fops", [])
        if not f.get("exclude", False)
        and today.year not in f.get("exclude_years", [])
    ]
    if not fops:
        st.warning("No active FOPs. Edit fop_config.json in the sidebar.")
        st.stop()

    all_account_ids = tuple({aid for fop in fops for aid in fop.get("account_ids", [])})

    with st.spinner("Loading transactions..."):
        try:
            operations = load_operations(api_key, all_account_ids, today.year)
        except FinMapAPIError as e:
            st.error(f"Failed to load operations: {e.message}")
            st.stop()

    if "last_loaded" not in st.session_state:
        st.session_state["last_loaded"] = datetime.now()

    ops_by_account: dict[str, list] = {}
    for op in operations:
        ops_by_account.setdefault(op.account_id, []).append(op)

    known_ids = {aid for fop in fops for aid in fop.get("account_ids", [])}
    unknown_ops = [op for op in operations if op.account_id not in known_ids]
    if unknown_ops:
        unknown_accs = {op.account_id for op in unknown_ops}
        labels = ", ".join(acc_label.get(a, f"ID:{a[:8]}…") for a in unknown_accs)
        st.warning(f"⚠️ {len(unknown_ops)} operations are not linked to any FOP. Accounts: {labels}")

    all_stats: list[FOPStats] = []
    for fop in fops:
        fop_ops = [op for aid in fop.get("account_ids", []) for op in ops_by_account.get(aid, [])]
        all_stats.append(compute_fop_stats(
            fop_name=fop["name"],
            operations=fop_ops,
            date_from=date(today.year, 1, 1),
            date_to=today,
            threshold=threshold,
            group=fop.get("group", "F2"),
        ))

    # Sort by usage descending
    all_stats.sort(key=lambda s: s.pct_used, reverse=True)

    acc_label = {a.id: a.label for a in accounts}
    inactive_names = {f["name"] for f in fops if f.get("inactive", False)}
    render_sidebar(accounts, fops, fop_config, all_stats, acc_label, threshold, soft_threshold)

    # ── Header ──
    st.markdown(f"## {today.year} Summary")
    st.divider()

    # ── FOP table ──
    st.markdown("#### FOP turnover usage")
    render_fop_table(all_stats, inactive_names, threshold, soft_threshold)

    st.divider()

    # ── Charts ──
    # Dominant earner hidden by default so it doesn't dwarf the others on the chart
    hidden_by_default = inactive_names | {"Doe"}

    # Read checkbox state from session_state so chart renders before checkboxes
    chart_stats = [
        s for s in all_stats
        if st.session_state.get(f"cb_{s.name}", s.name not in hidden_by_default)
    ]

    st.markdown("#### Income charts")
    tab1, tab2 = st.tabs(["📈 Cumulative", "📊 Daily"])
    with tab1:
        render_cumulative_chart(chart_stats, threshold, soft_threshold)
    with tab2:
        render_daily_bar_chart(chart_stats)

    # ── Chart FOP filter (checkboxes) — below chart ──
    cb_label, cb_all = st.columns([1, 7])
    with cb_label:
        st.caption("On chart:")
    with cb_all:
        all_checked = all(st.session_state.get(f"cb_{s.name}", s.name not in hidden_by_default) for s in all_stats)
        if st.button("Clear all" if all_checked else "Select all", key="cb_toggle"):
            for s in all_stats:
                st.session_state[f"cb_{s.name}"] = not all_checked
            st.rerun()

    checkbox_cols = st.columns(min(len(all_stats), 5))
    for i, stats in enumerate(all_stats):
        default = stats.name not in hidden_by_default
        checkbox_cols[i % len(checkbox_cols)].checkbox(stats.name, value=default, key=f"cb_{stats.name}")

    st.divider()

    # ── Monthly table ──
    st.markdown("#### Monthly income")
    render_monthly_table(all_stats)

    # ── Category table ──
    st.markdown("#### Category breakdown")
    render_category_table(operations)

    # ── Recent transactions ──
    st.markdown("#### Last 100 transactions")
    render_recent_transactions(operations, acc_label)



if __name__ == "__main__":
    main()

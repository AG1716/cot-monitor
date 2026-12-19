"""
Commodity Positioning Monitor
=============================
One card per commodity: positioning rank (0-100), zone bar, longs vs shorts,
open interest, history chart with optional price overlay, live price, and
reference levels (averages of past prices).

Setup (once):   pip install streamlit yfinance plotly pandas requests
Run:            python -m streamlit run cot_dashboard.py
Opens at        http://localhost:8501

This file is self-contained (it does not need cot_tracker.py).
Data: CFTC Commitments of Traders, disaggregated, futures only. Since 16 Dec 2026
the CFTC publishes twice a week at 3:30pm US Eastern: Monday positions on
Wednesday, Wednesday positions on Friday (before that: Tuesday data on Fridays).
Prices: Yahoo Finance via yfinance, refreshed every 60s, typically delayed.
Market indicators: S&P 500, Nasdaq, Dow, US 10-year yield, Dollar Index, VIX (Yahoo), real interest rate, central bank gold buying.
Trade setups: scans every market for trend, reversal, money-flow and big-player signals lining up.
Money flow: currency strength from 28 FX pairs, plus volume-based flow (Chaikin Money Flow).
"""
import datetime as dt
import io
import json
import os
import re
import zipfile
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

try:
    import yfinance as yf
    HAVE_YF = True
except ImportError:
    HAVE_YF = False

import setups_engine as eng   # the trade-setup rules (must sit in the same folder as this file)

# --------------------------------------------------------------------------
# Configuration. Edit MARKETS to add/remove commodities.
# (name, CFTC contract code, sector, Yahoo ticker, price unit)
# Markets whose code is missing from the CFTC file are skipped automatically.
# --------------------------------------------------------------------------
MARKETS = [
    ("Gold", "088691", "Metals", "GC=F", "USD/oz"),
    ("Silver", "084691", "Metals", "SI=F", "USD/oz"),
    ("Copper", "085692", "Metals", "HG=F", "USD/lb"),
    ("Platinum", "076651", "Metals", "PL=F", "USD/oz"),
    ("Palladium", "075651", "Metals", "PA=F", "USD/oz"),
    ("WTI Crude", "067651", "Energy", "CL=F", "USD/barrel"),
    ("Natural Gas", "023651", "Energy", "NG=F", "USD/MMBtu"),
    ("Heating Oil (ULSD)", "022651", "Energy", "HO=F", "USD/gallon"),
    ("Gasoline (RBOB)", "111659", "Energy", "RB=F", "USD/gallon"),
    ("Corn", "002602", "Agriculture", "ZC=F", "US cents/bushel"),
    ("Soybeans", "005602", "Agriculture", "ZS=F", "US cents/bushel"),
    ("Soybean Oil", "007601", "Agriculture", "ZL=F", "US cents/lb"),
    ("Soybean Meal", "026603", "Agriculture", "ZM=F", "USD/short ton"),
    ("Wheat (SRW)", "001602", "Agriculture", "ZW=F", "US cents/bushel"),
    ("Wheat (HRW)", "001612", "Agriculture", "KE=F", "US cents/bushel"),
    ("Sugar", "080732", "Agriculture", "SB=F", "US cents/lb"),
    ("Cotton", "033661", "Agriculture", "CT=F", "US cents/lb"),
    ("Coffee", "083731", "Agriculture", "KC=F", "US cents/lb"),
    ("Cocoa", "073732", "Agriculture", "CC=F", "USD/tonne"),
    ("Live Cattle", "057642", "Agriculture", "LE=F", "US cents/lb"),
    ("Lean Hogs", "054642", "Agriculture", "HE=F", "US cents/lb"),
]
SECTORS = ["Metals", "Energy", "Agriculture"]
TICKERS = {m[0]: m[3] for m in MARKETS}

# Trader group -> column prefix in the CFTC disaggregated file
GROUPS = {
    "Managed Money": "M_Money",
    "Swap Dealers": "Swap",
    "Producers / Merchants": "Prod_Merc",
    "Other Reportables": "Other_Rept",
}
GROUP_NOTE = {
    "Managed Money": "Hedge funds and other speculators. The group most people watch for trend and crowding.",
    "Swap Dealers": "Banks and dealers that hedge client swap books, often positioned opposite to funds.",
    "Producers / Merchants": "Commercial hedgers (producers, processors, merchants). Often positioned against the trend.",
    "Other Reportables": "Large traders that don't fit the other groups.",
}

ZONES = ["Capitulation", "Underweight", "Neutral", "Overweight", "Crowded"]
ZONE_COLORS = {"Capitulation": "#3b6fb6", "Underweight": "#2a9d8f", "Neutral": "#2e8b57",
               "Overweight": "#c98a1b", "Crowded": "#c0392b"}

# Market indicators shown above the overview (Yahoo Finance tickers)
INDICATORS = [  # Yahoo-based, in the order requested (Gold lives in the Metals cards below)
    dict(name="Stock Market (S&P 500)", ticker="^GSPC", kind="pct", unit="", color="#2e8b57"),
    dict(name="Stock Market (Nasdaq Composite)", ticker="^IXIC", kind="pct", unit="", color="#1f9d8f"),
    dict(name="Stock Market (Dow Jones)", ticker="^DJI", kind="pct", unit="", color="#5b8c2a"),
    dict(name="US 10-Year Treasury Yield", ticker="^TNX", kind="bp", unit="%", color="#d98e04"),
    dict(name="US Dollar Index (DXY)", ticker="DX-Y.NYB", kind="pct", unit="", color="#3b6fb6"),
    dict(name="S&P 500 Volatility (VIX)", ticker="^VIX", kind="pts", unit="", color="#c0392b"),
]
# Non-Yahoo indicators, filled from other sources (see get_real_rates / load_cb_net)
EXTRAS = [
    dict(name="Real interest rate (policy rate minus inflation)", ticker="REAL", kind="bp", unit="%", color="#7b4fa3",
         slow=False, missing="Real-rate data could not be loaded (see the note under the charts)."),
    dict(name="Central banks gold buying (net, per month)", ticker="CBGOLD", kind="t", unit=" t", color="#b8860b",
         slow=True, missing="No central bank file found yet (see the note under the charts)."),
]
ALL_IND = INDICATORS + EXTRAS
# Money flow: the 8 major currencies and every pair between them (28 pairs)
FX_CCY = ["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD"]
FX_PAIRS = [("EUR", "USD"), ("GBP", "USD"), ("AUD", "USD"), ("NZD", "USD"), ("USD", "JPY"), ("USD", "CHF"),
            ("USD", "CAD"), ("EUR", "GBP"), ("EUR", "JPY"), ("EUR", "CHF"), ("EUR", "AUD"), ("EUR", "CAD"),
            ("EUR", "NZD"), ("GBP", "JPY"), ("GBP", "CHF"), ("GBP", "AUD"), ("GBP", "CAD"), ("GBP", "NZD"),
            ("AUD", "JPY"), ("AUD", "CHF"), ("AUD", "CAD"), ("AUD", "NZD"), ("CAD", "JPY"), ("CAD", "CHF"),
            ("NZD", "JPY"), ("NZD", "CHF"), ("NZD", "CAD"), ("CHF", "JPY")]
FLOW_WINDOWS = {"1 hour": 1, "4 hours": 4, "24 hours": 24, "5 days": None}  # number of hourly bars
FLOW_EXTRA = [("S&P 500 (SPY)", "SPY", "Stocks & bonds"), ("Nasdaq 100 (QQQ)", "QQQ", "Stocks & bonds"),
              ("Small caps (IWM)", "IWM", "Stocks & bonds"), ("US long Treasuries (TLT)", "TLT", "Stocks & bonds"),
              ("US Dollar fund (UUP)", "UUP", "Stocks & bonds"),
              ("Bitcoin (BTC-USD)", "BTC-USD", "Crypto"), ("Ethereum (ETH-USD)", "ETH-USD", "Crypto")]
URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"
CACHE = Path("cot_cache")
GROUP_COLS = [f"{p}_Positions_{s}_All" for p in GROUPS.values() for s in ("Long", "Short")]
# The CFTC's variable list and the data files have used different names for the date column
DATE_COLS = ["Report_Date_as_YYYY-MM-DD", "As_of_Date_Form_YYYY-MM-DD"]

CSS = """
<style>
.cot-head{display:flex;justify-content:space-between;align-items:flex-start;gap:1rem}
.cot-name{font-size:1.7rem;font-weight:700;line-height:1.1}
.cot-sub{font-size:.72rem;letter-spacing:.08em;text-transform:uppercase;opacity:.6;margin-top:.3rem}
.cot-rank-label{font-size:.66rem;letter-spacing:.16em;opacity:.6;text-align:right}
.cot-rank{font-size:2.1rem;font-weight:800;font-family:ui-monospace,Consolas,monospace;text-align:right;line-height:1.1}
.cot-delta{font-size:.78rem;text-align:right}
.up{color:#1e8e5a}.down{color:#c0392b}.muted{opacity:.6}
.cot-row{display:flex;align-items:center;gap:.9rem;font-size:.7rem;letter-spacing:.1em;text-transform:uppercase;margin:.8rem 0 .4rem}
.cot-oi{flex:1;height:6px;background:rgba(127,127,127,.2);border-radius:4px;position:relative}
.cot-oi-fill{height:100%;border-radius:4px}
.cot-oi i{position:absolute;top:-3px;width:1px;height:12px;background:rgba(127,127,127,.5)}
.cot-oi-val{font-size:.78rem;letter-spacing:0;text-transform:none;font-family:ui-monospace,Consolas,monospace;white-space:nowrap}
.cot-box{background:rgba(127,127,127,.07);border:1px solid rgba(127,127,127,.2);border-radius:10px;padding:.8rem 1rem;margin:.6rem 0}
.cot-box-title{font-size:.68rem;letter-spacing:.16em;text-transform:uppercase;opacity:.6}
.zwrap{position:relative;margin:38px 0 26px}
.zonebar{display:flex;height:12px;border-radius:3px;overflow:hidden}
.zone{height:100%}
.zmark{position:absolute;top:-5px;width:3px;height:22px;background:currentColor;transform:translateX(-50%)}
.zavg{position:absolute;top:-3px;width:2px;height:18px;background:#d98e04;transform:translateX(-50%)}
.ztag{position:absolute;top:-34px;transform:translateX(-50%);padding:2px 9px;border-radius:5px;color:#fff;font-size:.72rem;font-weight:600;white-space:nowrap}
.zaxis span{position:absolute;top:18px;transform:translateX(-50%);font-size:.65rem;opacity:.55}
.zleg{display:flex;flex-wrap:wrap;gap:1.1rem;font-size:.75rem;opacity:.85;margin-top:.3rem}
.zleg b{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px}
.zleg u{display:inline-block;width:2px;height:11px;background:#d98e04;margin-right:5px;vertical-align:middle;text-decoration:none}
.zleg .on{font-weight:700;opacity:1}
.stats{display:grid;grid-template-columns:1.2fr 1fr 1fr 1fr;border:1px solid rgba(127,127,127,.2);border-radius:10px;background:rgba(127,127,127,.07);margin:.6rem 0}
.stat{padding:.8rem 1rem;border-right:1px solid rgba(127,127,127,.2)}
.stat:last-child{border-right:none}
.stat-label{font-size:.76rem;opacity:.7;margin-bottom:.35rem}
.stat-value{font-size:1.4rem;font-weight:700;font-family:ui-monospace,Consolas,monospace}
.ls{display:flex;justify-content:space-between;font-size:.8rem;font-family:ui-monospace,Consolas,monospace;margin-top:.15rem}
.cot-price{font-size:.88rem;margin-top:.4rem;line-height:1.7}
.pill-date{float:right;font-size:.72rem;font-family:ui-monospace,Consolas,monospace;border:1px solid rgba(127,127,127,.35);border-radius:999px;padding:3px 12px;margin-top:1.2rem}
.cot-table{width:100%;border-collapse:collapse;font-size:.85rem}
.cot-table th{text-align:left;font-size:.68rem;letter-spacing:.1em;text-transform:uppercase;opacity:.6;padding:.4rem .5rem;border-bottom:1px solid rgba(127,127,127,.3)}
.cot-table td{padding:.45rem .5rem;border-bottom:1px solid rgba(127,127,127,.15)}
.pill{display:inline-block;color:#fff;font-size:.7rem;font-weight:600;border-radius:5px;padding:1px 8px}
.mini{width:90px;height:6px;background:rgba(127,127,127,.2);border-radius:3px;display:inline-block;vertical-align:middle;margin-right:6px}
.mini div{height:100%;border-radius:3px}
.ind-name{font-size:.7rem;letter-spacing:.12em;text-transform:uppercase;opacity:.65}
.ind-val{font-size:2rem;font-weight:800;font-family:ui-monospace,Consolas,monospace;line-height:1.15;margin-top:.15rem}
.ind-chg{font-size:.85rem;font-family:ui-monospace,Consolas,monospace}
.ind-sub{font-size:.76rem;opacity:.7;margin-top:.35rem;line-height:1.55}
@media (max-width:800px){.stats{grid-template-columns:1fr 1fr}.cot-name{font-size:1.3rem}}
/* Phones and tablets: wide tables scroll sideways instead of squeezing, smaller headings and margins */
@media (max-width:768px){
  .cot-table,.ts-table{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch}
  .ind-val{font-size:1.5rem}
  .pill-date{float:none;display:inline-block;margin-top:.2rem}
  h1{font-size:1.6rem !important}
  [data-testid="stMainBlockContainer"],.block-container{padding-left:1rem !important;padding-right:1rem !important}
}
</style>
"""


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------
def load_year(year: int) -> pd.DataFrame:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"fut_disagg_{year}.zip"
    if year == dt.date.today().year or not path.exists():
        try:
            r = requests.get(URL.format(year=year), timeout=60,
                             headers={"User-Agent": "cot-monitor/1.0"})
            r.raise_for_status()
            path.write_bytes(r.content)
        except Exception:
            if not path.exists():
                raise  # nothing cached to fall back on
    with zipfile.ZipFile(path) as z:
        with z.open(z.namelist()[0]) as f:
            df = pd.read_csv(io.TextIOWrapper(f, encoding="latin-1"),
                             dtype={"CFTC_Contract_Market_Code": str}, low_memory=False)
    # Some columns have doubled underscores (e.g. Swap__Positions_Long_All)
    df.columns = [re.sub(r"_+", "_", c.strip()) for c in df.columns]
    date_col = next((c for c in DATE_COLS if c in df.columns), None)
    if date_col is None:
        raise ValueError(f"No date column found in CFTC file for {year}")
    df = df.rename(columns={date_col: "report_date"})
    return df[["CFTC_Contract_Market_Code", "report_date", "Open_Interest_All"] + GROUP_COLS]


@st.cache_data(ttl=3600, show_spinner="Downloading CFTC data...")
def get_raw(n_years: int):
    this_year = dt.date.today().year
    frames, failed = [], []
    for y in range(this_year - n_years + 1, this_year + 1):
        try:
            frames.append(load_year(y))
        except Exception:
            failed.append(y)
    if not frames:
        return None, failed
    raw = pd.concat(frames, ignore_index=True)
    raw["code"] = raw["CFTC_Contract_Market_Code"].astype(str).str.strip()
    raw["date"] = pd.to_datetime(raw["report_date"])
    return raw, failed


@st.cache_data(ttl=3600, show_spinner=False)
def get_group(group: str, years: int):
    """Per-market metrics for one trader group over a lookback window.
    The CFTC now publishes twice a week, so every 'one week ago' style comparison
    uses calendar dates (nearest report to N days earlier), not row counts."""
    raw, failed = get_raw(years + 1)
    out = {}
    if raw is None:
        return out, failed
    p = GROUPS[group]
    for name, code, sector, ticker, unit in MARKETS:
        s = raw[raw["code"] == code].drop_duplicates("date").sort_values("date").set_index("date")
        if len(s) < 30:
            continue
        w = pd.DataFrame({
            "long": s[f"{p}_Positions_Long_All"].astype(float),
            "short": s[f"{p}_Positions_Short_All"].astype(float),
            "oi": s["Open_Interest_All"].astype(float),
        })
        w["net"] = w["long"] - w["short"]
        w["net_pct"] = 100 * w["net"] / w["oi"].where(w["oi"] > 0)
        w = w.dropna()
        if w.empty:
            continue
        w = w[w.index >= w.index[-1] - pd.Timedelta(days=int(years * 365.25))]
        if len(w) < 20:
            continue
        lo, hi = w["net_pct"].min(), w["net_pct"].max()
        span = hi - lo
        # Rank: where net position (as % of open interest) sits in its window range
        w["rank"] = 100 * (w["net_pct"] - lo) / span if span > 0 else 50.0
        flat = 100 * (0 - lo) / span if span > 0 else None
        last_date = w.index[-1]

        def at(days):
            i = w.index.get_indexer([last_date - pd.Timedelta(days=days)], method="nearest")[0]
            return w.iloc[i]

        last, prev = w.iloc[-1], at(7)
        if prev.name == last.name:
            prev = w.iloc[-2]
        # One point per calendar week so the denser recent data doesn't skew the average
        weekly_rank = w["rank"].resample("W").last().dropna()
        vals = [float(at(7 * k)["net_pct"]) for k in range(13)]  # now, 1w ago, ... 12w ago
        oi_lo, oi_hi = w["oi"].min(), w["oi"].max()
        gross = last["long"] + last["short"]
        out[name] = dict(
            sector=sector, ticker=ticker, unit=unit, date=last_date,
            rank=float(last["rank"]), d_rank=float(last["rank"] - prev["rank"]),
            avg=float(weekly_rank.mean()), flat=flat,
            oi_pct=float(100 * (last["oi"] - oi_lo) / (oi_hi - oi_lo)) if oi_hi > oi_lo else 50.0,
            oi_chg_4w=float(100 * (last["oi"] / at(28)["oi"] - 1)),
            long_share=float(100 * last["long"] / gross) if gross > 0 else 50.0,
            short_share=float(100 * last["short"] / gross) if gross > 0 else 50.0,
            long_chg=float(100 * (last["long"] / prev["long"] - 1)) if prev["long"] else 0.0,
            short_chg=float(100 * (last["short"] / prev["short"] - 1)) if prev["short"] else 0.0,
            avg_chg_12w=float((vals[0] - vals[12]) / 12),
            higher_12w=int(sum(v > vals[0] for v in vals[1:])),
            crowd=float(last["net_pct"]), net=int(last["net"]),
            series=w[["rank", "net_pct", "net"]],
        )
    return out, failed


@st.cache_data(ttl=60)
def get_quotes() -> pd.DataFrame:
    raw = yf.download(list(TICKERS.values()), period="7d", interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    rows = []
    for name, t in TICKERS.items():
        try:
            c = raw[t]["Close"].dropna()
            last, prev = float(c.iloc[-1]), float(c.iloc[-2])
            rows.append({"market": name, "price": last, "chg": 100 * (last / prev - 1)})
        except Exception:
            continue
    return pd.DataFrame(rows).set_index("market")


@st.cache_data(ttl=3600, show_spinner=False)
def get_all_history(start: str) -> dict:
    raw = yf.download(list(TICKERS.values()), start=start, interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    out = {}
    for t in TICKERS.values():
        try:
            s = raw[t]["Close"].dropna()
            s.index = pd.DatetimeIndex(s.index).tz_localize(None)
            out[t] = s
        except Exception:
            continue
    return out


def _fix_yield(ticker: str, s: pd.Series) -> pd.Series:
    """Yahoo has at times quoted ^TNX as the yield x10 (42.5 for 4.25%). No 10-year yield is
    anywhere near 20%, so a median above 20 means the x10 quoting is in use."""
    return s / 10 if ticker == "^TNX" and len(s) and float(s.median()) > 20 else s


@st.cache_data(ttl=3600, show_spinner=False)
def get_indicator_history() -> dict:
    start = (dt.date.today() - dt.timedelta(days=760)).isoformat()
    raw = yf.download([i["ticker"] for i in INDICATORS], start=start, interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    out = {}
    for i in INDICATORS:
        try:
            ser = raw[i["ticker"]]["Close"].dropna()
            ser.index = pd.DatetimeIndex(ser.index).tz_localize(None)
            out[i["ticker"]] = _fix_yield(i["ticker"], ser)
        except Exception:
            continue
    return out


HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


_ERRS: list = []


def _host(url: str) -> str:
    return url.split("/")[2] if "//" in url else url


def _get(url: str, tries: int = 2, json_body=None):
    for _ in range(tries):
        try:
            if json_body is None:
                r = requests.get(url, headers=HDR, timeout=20)
            else:
                r = requests.post(url, json=json_body, headers=HDR, timeout=20)
            if r.status_code == 200 and r.text.strip():
                return r
            _ERRS.append(f"{_host(url)}: HTTP {r.status_code}")
        except Exception as e:
            _ERRS.append(f"{_host(url)}: {type(e).__name__}")
    return None


def _fred(series_id: str):
    r = _get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}")
    if r is None:
        return None
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["v"] = pd.to_numeric(df["v"], errors="coerce")   # FRED writes "." for missing days
    ser = df.dropna().set_index("date")["v"]
    return ser if len(ser) > 12 else None


def _policy_rate():
    """Effective fed funds rate (daily). Order: NY Fed, FRED, then Yahoo 13-week T-bill as a rough proxy."""
    try:
        start = (dt.date.today() - dt.timedelta(days=800)).isoformat()
        r = _get("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
                 f"?startDate={start}&endDate={dt.date.today().isoformat()}")
        if r is not None:
            rows = r.json().get("refRates", [])
            ser = pd.Series({pd.Timestamp(x["effectiveDate"]): float(x["percentRate"]) for x in rows}).sort_index()
            if len(ser) > 12:
                return ser, "New York Fed effective fed funds rate"
    except Exception:
        pass
    try:
        ser = _fred("DFF")
        if ser is not None:
            return ser, "FRED effective fed funds rate (DFF)"
    except Exception:
        pass
    try:
        raw = yf.download("^IRX", period="2y", interval="1d", progress=False, auto_adjust=True)
        c = raw["Close"]
        c = c.iloc[:, 0] if hasattr(c, "columns") else c
        c = c.dropna()
        c.index = pd.DatetimeIndex(c.index).tz_localize(None)
        if len(c) > 12:
            return c, "Yahoo 13-week T-bill yield (a rough stand-in for the policy rate)"
    except Exception:
        pass
    return None, ""


MAX_CPI_AGE_DAYS = 75


def _fresh(yoy, label: str) -> bool:
    if yoy is None or len(yoy) < 6:
        _ERRS.append(f"{label}: not enough months")
        return False
    if (pd.Timestamp(dt.date.today()) - yoy.index[-1]).days > MAX_CPI_AGE_DAYS:
        _ERRS.append(f"{label}: stale, newest month is {yoy.index[-1]:%b %Y}")
        return False
    return True


def _yoy_from_index(idx, label: str = "CPI"):
    """Year-over-year % by matching each month with the same month a year earlier (robust to missing months).
    Returns None, and logs why, if the newest month is too old to call 'current'."""
    idx = idx.sort_index()
    prior = idx.copy()
    prior.index = prior.index + pd.DateOffset(years=1)
    yoy = ((idx / prior.reindex(idx.index) - 1) * 100).dropna()
    if len(yoy) < 6:
        _ERRS.append(f"{label}: not enough months")
        return None
    return yoy if _fresh(yoy, label) else None


def _cpi_yoy():
    """Headline US CPI inflation, year over year, monthly. Tries BLS (GET, then POST), OECD, DBnomics, then FRED."""
    y = dt.date.today().year
    # 1) BLS public API, no key needed
    for body in (None, {"seriesid": ["CUUR0000SA0"], "startyear": str(y - 3), "endyear": str(y)}):
        try:
            if body is None:
                r = _get("https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0"
                         f"?startyear={y - 3}&endyear={y}")
            else:
                r = _get("https://api.bls.gov/publicAPI/v1/timeseries/data/", json_body=body)
            if r is None:
                continue
            js = r.json()
            if js.get("status") != "REQUEST_SUCCEEDED":
                _ERRS.append("api.bls.gov: " + "; ".join(js.get("message", [])[:1] or [str(js.get("status"))]))
                continue
            data = js["Results"]["series"][0]["data"]
            idx = pd.Series({pd.Timestamp(int(d["year"]), int(d["period"][1:]), 1): float(d["value"])
                             for d in data if d["period"].startswith("M") and d["period"] != "M13"})
            yoy = _yoy_from_index(idx, "api.bls.gov")
            if yoy is not None:
                return yoy, "US Bureau of Labor Statistics CPI-U, all items, year over year"
        except Exception as e:
            _ERRS.append(f"api.bls.gov parse: {type(e).__name__}")
    # 2) OECD: US consumer price inflation, year over year, already calculated by the OECD
    try:
        start = f"{y - 3}-01"
        r = _get("https://sdmx.oecd.org/public/rest/data/OECD.SDD.TPS,DSD_PRICES@DF_PRICES_ALL/"
                 f"USA.M.N.CPI.PA._T.N.GY?startPeriod={start}&format=csvfilewithlabels")
        if r is not None:
            df = pd.read_csv(io.StringIO(r.text))
            cols = {c.upper(): c for c in df.columns}
            per, val = cols.get("TIME_PERIOD"), cols.get("OBS_VALUE")
            if per is None or val is None:
                _ERRS.append("sdmx.oecd.org: unexpected columns")
            else:
                d = pd.DataFrame({"p": pd.to_datetime(df[per].astype(str) + "-01", errors="coerce"),
                                  "v": pd.to_numeric(df[val], errors="coerce")}).dropna()
                yoy = d.drop_duplicates("p", keep="last").set_index("p")["v"].sort_index()
                yoy = yoy if _fresh(yoy, "sdmx.oecd.org") else None
                if yoy is not None:
                    return yoy, "OECD consumer price inflation, United States, year over year"
    except Exception as e:
        _ERRS.append(f"sdmx.oecd.org parse: {type(e).__name__}")
    # 3) DBnomics mirror of the same BLS series
    try:
        r = _get("https://api.db.nomics.world/v22/series/BLS/cu/CUUR0000SA0?observations=1&format=json")
        if r is not None:
            doc = r.json()["series"]["docs"][0]
            idx = pd.Series({pd.Timestamp(per + "-01"): float(v) for per, v in zip(doc["period"], doc["value"])
                             if v not in ("NA", None)})
            yoy = _yoy_from_index(idx, "db.nomics.world")
            if yoy is not None:
                return yoy, "BLS CPI-U, all items, year over year (via DBnomics)"
    except Exception as e:
        _ERRS.append(f"db.nomics.world parse: {type(e).__name__}")
    # 4) FRED
    try:
        idx = _fred("CPIAUCSL")
        if idx is not None:
            yoy = _yoy_from_index(idx, "fred.stlouisfed.org")
            if yoy is not None:
                return yoy, "FRED CPI-U (CPIAUCSL), year over year"
    except Exception as e:
        _ERRS.append(f"fred parse: {type(e).__name__}")
    return None, ""


@st.cache_data(ttl=900, show_spinner=False)
def get_real_rates(infl_manual: float = 0.0) -> tuple:
    """Real interest rate = policy rate - inflation. Returns (series or None, detail text, note text)."""
    _ERRS.clear()
    rate, rsrc = _policy_rate()
    yoy, isrc = _cpi_yoy()
    if yoy is None and infl_manual > 0:
        yoy, isrc = pd.Series([infl_manual], index=[pd.Timestamp(dt.date.today().replace(day=1))]), \
            f"the {infl_manual:.1f}% inflation you typed in the sidebar"
    if rate is None or yoy is None:
        miss = []
        if rate is None:
            miss.append("the policy interest rate")
        if yoy is None:
            miss.append("current inflation data (type the latest CPI % into the sidebar box to use your own)")
        why = "; ".join(dict.fromkeys(_ERRS)) or "no detail"
        return None, "", ("Real interest rate: could not load " + " and ".join(miss)
                          + f". What failed on this computer: {why}."), None
    monthly = rate.resample("MS").mean()
    df = pd.concat([monthly.rename("r"), yoy.rename("i")], axis=1, sort=True).dropna()
    if len(yoy) == 1:   # constant manual inflation: use every month of the rate history
        df = pd.DataFrame({"r": monthly, "i": float(yoy.iloc[0])}).dropna()
    if df.empty:
        return None, "", "Real interest rate: the rate and inflation series did not overlap.", None
    real = (df["r"] - df["i"]).copy()
    r_now, i_now = float(rate.iloc[-1]), float(yoy.iloc[-1])
    real.loc[rate.index[-1]] = r_now - i_now   # current point: latest rate minus latest inflation
    real = real[~real.index.duplicated(keep="last")].sort_index()
    detail = (f"Policy rate {r_now:.2f}% minus inflation {i_now:.1f}%"
              + ("" if len(yoy) == 1 else f" (CPI for {yoy.index[-1]:%b %Y})"))
    note = (f"Real interest rate = policy rate minus inflation. Rate: {rsrc}. Inflation: {isrc}. "
            "CPI is published monthly (about two weeks after month end), so the inflation figure is "
            "a month old; the rate updates daily.")
    return real, detail, note, (r_now, i_now, f"{yoy.index[-1]:%b %Y}" if len(yoy) > 1 else "your input")


def load_cb_net(folder: Path = Path(".")) -> tuple:
    """Reads cb_gold_net.csv (date, net_tonnes; positive = net buying) from the dashboard folder.
    Returns (series or None, message)."""
    f = folder / "cb_gold_net.csv"
    if not f.exists():
        return None, "missing"
    try:
        df = pd.read_csv(f)
        df.columns = [str(c).strip().lower() for c in df.columns]
        dcol = next(c for c in df.columns if "date" in c or "month" in c)
        tcol = next(c for c in df.columns if c != dcol)
        d = pd.DataFrame({"date": pd.to_datetime(df[dcol], errors="coerce"),
                          "v": pd.to_numeric(df[tcol].astype(str).str.replace(",", ""), errors="coerce")}).dropna()
        ser = d.sort_values("date").set_index("date")["v"]
        ser.index = ser.index.to_period("M").to_timestamp()
        return (ser, "ok") if len(ser) >= 2 else (None, "Need at least 2 rows in cb_gold_net.csv.")
    except StopIteration:
        return None, "cb_gold_net.csv needs a date column and a net-tonnes column."
    except Exception as e:
        return None, f"Could not read cb_gold_net.csv ({type(e).__name__})."


def cb_status(ser) -> str:
    """Plain-language read of the monthly net purchases: latest month, 3-month sum, consecutive buying months."""
    last = ser.index[-1]
    window = ser[ser.index > last - pd.DateOffset(months=3)]
    streak, cur = 0, last
    while cur in ser.index and ser[cur] > 0:
        streak += 1
        cur = cur - pd.DateOffset(months=1)
    word = "BUYING" if ser.iloc[-1] > 0 else "SELLING" if ser.iloc[-1] < 0 else "FLAT"
    txt = f"Latest month: net {word} ({ser.iloc[-1]:+,.0f} t)"
    if streak >= 2:
        txt += f", {streak} months in a row"
    txt += f"<br>Last 3 months: {window.sum():+,.0f} t net ({len(window)} of 3 months on file)"
    return txt


@st.cache_data(ttl=60)
def get_indicator_quotes() -> dict:
    raw = yf.download([i["ticker"] for i in INDICATORS], period="7d", interval="1d",
                      group_by="ticker", progress=False, auto_adjust=True)
    out = {}
    for i in INDICATORS:
        try:
            c = _fix_yield(i["ticker"], raw[i["ticker"]]["Close"].dropna())
            out[i["ticker"]] = (float(c.iloc[-1]), float(c.iloc[-2]))
        except Exception:
            continue
    return out


def fmt_change(kind: str, v: float, prev: float) -> str:
    if kind == "bp":
        return f"{(v - prev) * 100:+.1f} bp"
    if kind == "t":
        return f"{v - prev:+,.1f} t"
    if kind == "pts":
        return f"{v - prev:+.2f} pts ({100 * (v / prev - 1):+.1f}%)"
    return f"{100 * (v / prev - 1):+.2f}%"


def vix_regime(v: float) -> str:
    # Common rules of thumb, not official thresholds
    if v < 15:
        return "Calm (under 15)"
    if v < 20:
        return "Normal (15-20)"
    if v < 30:
        return "Elevated (20-30)"
    return "High stress (30+)"


def real_rate_verdict(real: float) -> tuple:
    """Plain-language label for the real rate (rule-of-thumb cut-offs, not official thresholds)."""
    if real <= -3:
        return "Deeply negative", "down", "Savers are getting poorer: inflation is eating the interest they earn."
    if real < -0.5:
        return "Negative", "down", "Savers lose purchasing power: inflation is higher than the interest rate."
    if real <= 0.5:
        return "Around zero", "muted", "Interest roughly matches inflation, so savers about break even."
    if real <= 2.5:
        return "Positive", "up", "Savers earn more than inflation, so their money gains purchasing power."
    return "Strongly positive", "up", "Savers earn well above inflation; borrowing is costly in real terms."


def grid(items: list):
    """Yield (column, item) in rows of 3 so six or more cards stay readable."""
    for k in range(0, len(items), 3):
        row = items[k:k + 3]
        for col, it in zip(st.columns(3), row):
            yield col, it


def indicator_values(hist: dict) -> None:
    try:
        q = get_indicator_quotes()
    except Exception:
        q = {}
    for col, i in grid(ALL_IND):
        with col, st.container(border=True):
            ser = hist.get(i["ticker"])
            pair = q.get(i["ticker"])
            if pair is None and ser is not None and len(ser) >= 2:
                pair = (float(ser.iloc[-1]), float(ser.iloc[-2]))
            if pair is None:
                st.markdown(f'<div class="ind-name">{i["name"]}</div><div class="cot-price muted">'
                            f'{i.get("missing", "Unavailable right now.")}</div>', unsafe_allow_html=True)
                continue
            v, prev = pair
            up = v >= prev
            parts = hist.get("_REAL_PARTS") if i["ticker"] == "REAL" else None
            if parts:
                r_now, i_now, cpi_month = parts
                real_now = r_now - i_now
                cpi_label = 'your input' if cpi_month == 'your input' else 'CPI ' + cpi_month
                verdict, tone, meaning = real_rate_verdict(real_now)
                st.markdown(
                    f'<div class="ind-name">{i["name"]}</div>'
                    f'<div class="ind-sub">real rate = interest rate &minus; inflation</div>'
                    f'<div class="ind-val" style="font-size:1.05rem">{r_now:.2f}% &minus; {i_now:.1f}% = '
                    f'<span class="{tone}">{real_now:+.2f}%</span></div>'
                    f'<div class="ind-sub">Fed rate &minus; inflation ({cpi_label}) = real rate</div>'
                    f'<div class="ind-chg {tone}"><b>{verdict.upper()}</b></div>'
                    f'<div class="ind-sub">{meaning}<br>'
                    f'{fmt_change("bp", v, prev)} vs previous month</div>', unsafe_allow_html=True)
                continue
            sub = []
            if i.get("slow") and ser is not None:
                sub.append(cb_status(ser))
                sub.append(f"Month: {ser.index[-1]:%b %Y} (World Gold Council, published monthly with a lag)")
            elif i["ticker"] == "REAL" and ser is not None:
                if hist.get("_REAL_DETAIL"):
                    sub.append(hist["_REAL_DETAIL"])
            elif ser is not None and len(ser) > 40:
                year = ser.iloc[-252:]
                sub.append(f"52-week range {year.min():,.2f}{i['unit']} to {year.max():,.2f}{i['unit']}")
                m = ser.iloc[ser.index.get_indexer([ser.index[-1] - pd.Timedelta(days=30)], method="nearest")[0]]
                sub.append(f"1-month change {fmt_change(i['kind'], float(ser.iloc[-1]), float(m))}")
            if i["kind"] == "pts":
                sub.append(f"Regime: {vix_regime(v)}")
            st.markdown(
                f'<div class="ind-name">{i["name"]}</div>'
                f'<div class="ind-val">{v:,.{1 if i["kind"] == "t" else 2}f}{i["unit"]}</div>'
                f'<div class="ind-chg {"up" if up else "down"}">{"▲" if up else "▼"} '
                f'{fmt_change(i["kind"], v, prev)} <span class="muted">{"vs previous report on file" if i.get("slow") else "vs previous close" if i["ticker"] != "REAL" else "vs previous month"}</span></div>'
                f'<div class="ind-sub">{"<br>".join(sub)}</div>', unsafe_allow_html=True)


def indicator_charts(hist: dict, days: int) -> None:
    for col, i in grid(ALL_IND):
        with col:
            ser = hist.get(i["ticker"])
            if ser is None or ser.empty:
                st.info(f"No chart data for {i['name']}.")
                continue
            sub = ser[ser.index >= ser.index[-1] - pd.Timedelta(days=max(days, 730 if i.get("slow") else 0))]
            if len(sub) < 2:
                sub = ser
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=sub.index, y=sub.values, mode="lines", name=i["name"],
                                     line=dict(color=i["color"], width=1.8),
                                     hovertemplate="%{y:,.2f}" + i["unit"] + "<extra></extra>"))
            if i["kind"] == "pts":  # reference lines at the usual 'elevated' and 'high stress' levels
                for lvl in (20, 30):
                    fig.add_trace(go.Scatter(x=[sub.index[0], sub.index[-1]], y=[lvl, lvl], mode="lines",
                                             line=dict(color="rgba(127,127,127,.6)", width=1, dash="dot"),
                                             hoverinfo="skip", showlegend=False))
            fig.update_layout(height=230, margin=dict(l=8, r=8, t=8, b=8), showlegend=False,
                              hovermode="x unified")
            st.plotly_chart(fig, config={"displaylogo": False}, key=f"ind_chart_{i['ticker']}")


ind_fragment = st.fragment(run_every=60)(indicator_values) if hasattr(st, "fragment") else indicator_values


@st.cache_data(ttl=60, show_spinner=False)
def get_fx_hourly() -> pd.DataFrame:
    tickers = [f"{b}{q}=X" for b, q in FX_PAIRS]
    raw = yf.download(tickers, period="5d", interval="1h", group_by="ticker",
                      progress=False, auto_adjust=True)
    cols = {}
    for b, q in FX_PAIRS:
        try:
            ser = raw[f"{b}{q}=X"]["Close"].dropna()
            if len(ser) > 5:
                cols[f"{b}{q}"] = ser
        except Exception:
            continue
    return pd.DataFrame(cols)


def fx_changes(prices: pd.DataFrame, bars) -> dict:
    """% change of each pair over the last `bars` hourly bars (None = whole 5-day window)."""
    out = {}
    for b, q in FX_PAIRS:
        col = f"{b}{q}"
        if col not in prices:
            continue
        ser = prices[col].dropna()
        n = len(ser) - 1 if bars is None else bars
        if n < 1 or len(ser) <= n:
            continue
        out[(b, q)] = 100 * (float(ser.iloc[-1]) / float(ser.iloc[-1 - n]) - 1)
    return out


def currency_strength(changes: dict) -> pd.Series:
    """Average move of each currency across all its pairs: +change when it is the base
    currency of a pair, -change when it is the quote currency."""
    score = {c: [] for c in FX_CCY}
    for (b, q), r in changes.items():
        score[b].append(r)
        score[q].append(-r)
    return pd.Series({c: sum(v) / len(v) for c, v in score.items() if v}).sort_values()


def chaikin_money_flow(df: pd.DataFrame, n: int):
    """Chaikin Money Flow: volume-weighted position of each close within its day's range,
    from -1 (closing near lows on volume) to +1 (closing near highs on volume)."""
    d = df.tail(n)
    rng = (d["High"] - d["Low"]).where(d["High"] != d["Low"])
    mfv = (((d["Close"] - d["Low"]) - (d["High"] - d["Close"])) / rng).fillna(0) * d["Volume"]
    vol = float(d["Volume"].sum())
    return float(mfv.sum()) / vol if vol > 0 else None


def flow_label(cmf: float):
    # +/-0.10 are common rules of thumb, not official thresholds
    if cmf >= 0.10:
        return "Inflow", "#1e8e5a"
    if cmf <= -0.10:
        return "Outflow", "#c0392b"
    return "Balanced", "#7a7a7a"


@st.cache_data(ttl=300, show_spinner=False)
def get_flow_table() -> pd.DataFrame:
    assets = [(m[0], m[3], "Commodities") for m in MARKETS] + FLOW_EXTRA
    raw = yf.download([a[1] for a in assets], period="3mo", interval="1d", group_by="ticker",
                      progress=False, auto_adjust=True)
    rows = []
    for name, t, grp in assets:
        try:
            d = raw[t][["High", "Low", "Close", "Volume"]].dropna()
            if len(d) < 25:
                continue
            c, v = d["Close"], d["Volume"]
            cmf20, cmf5 = chaikin_money_flow(d, 20), chaikin_money_flow(d, 5)
            if cmf20 is None or cmf5 is None:
                continue
            avg_vol = float(v.iloc[-21:-1].mean())
            rows.append(dict(name=name, group=grp, chg=100 * (float(c.iloc[-1]) / float(c.iloc[-2]) - 1),
                             relvol=float(v.iloc[-1]) / avg_vol if avg_vol > 0 else None,
                             cmf20=cmf20, cmf5=cmf5))
        except Exception:
            continue
    return pd.DataFrame(rows)


def flow_panel() -> None:
    view = st.radio("View", ["Currency flows (FX)", "Volume flows (markets)"], horizontal=True, key="flow_view")
    if view.startswith("Currency"):
        win = st.radio("Time window", list(FLOW_WINDOWS), index=2, horizontal=True, key="flow_window")
        try:
            prices = get_fx_hourly()
        except Exception as e:
            st.warning(f"Could not load currency data ({type(e).__name__}). The rest of the dashboard is unaffected.")
            return
        changes = fx_changes(prices, FLOW_WINDOWS[win])
        if len(changes) < 10:
            st.warning("Not enough currency data came back from Yahoo Finance right now. Try again in a minute.")
            return
        strength = currency_strength(changes)
        fig = go.Figure()
        fig.add_trace(go.Bar(x=strength.values, y=list(strength.index), orientation="h",
                             marker_color=["#1e8e5a" if v >= 0 else "#c0392b" for v in strength.values],
                             text=[f"{v:+.2f}%" for v in strength.values], textposition="outside",
                             hovertemplate="%{y}: %{x:+.3f}%<extra></extra>"))
        fig.update_layout(height=330, margin=dict(l=8, r=30, t=8, b=8), showlegend=False,
                          xaxis=dict(ticksuffix="%", zeroline=True))
        left, right = st.columns([3, 2])
        with left:
            st.markdown(f"**Currency strength, last {win}** (average move across each currency's pairs)")
            st.plotly_chart(fig, config={"displaylogo": False}, key="fx_strength_chart")
        with right:
            st.markdown("**Biggest pair moves**")
            rows = ""
            for (b, q), r in sorted(changes.items(), key=lambda kv: -abs(kv[1]))[:10]:
                into, out = (b, q) if r > 0 else (q, b)
                rows += (f'<tr><td><b>{b}/{q}</b></td><td class="{"up" if r >= 0 else "down"}">{r:+.2f}%</td>'
                         f'<td>into {into} · out of {out}</td></tr>')
            st.markdown('<table class="cot-table"><tr><th>Pair</th><th>Change</th><th>Flow signal</th></tr>'
                        f'{rows}</table>', unsafe_allow_html=True)
        strong, weak = strength.index[-1], strength.index[0]
        gap = f"Strongest: **{strong}** ({strength.iloc[-1]:+.2f}%) · Weakest: **{weak}** ({strength.iloc[0]:+.2f}%)."
        for (b, q), r in changes.items():
            if {b, q} == {strong, weak}:
                gap += f" They trade as {b}/{q}, which moved {r:+.2f}% over this window."
        st.markdown(gap)
        st.caption(f"Last updated {pd.Timestamp.now():%H:%M:%S}. Refreshes every 60 s.")
    else:
        grp = st.radio("Group", ["All", "Commodities", "Stocks & bonds", "Crypto"], horizontal=True, key="flow_group")
        try:
            df = get_flow_table()
        except Exception as e:
            st.warning(f"Could not load volume data ({type(e).__name__}). The rest of the dashboard is unaffected.")
            return
        if df.empty:
            st.warning("No volume data came back from Yahoo Finance right now.")
            return
        if grp != "All":
            df = df[df["group"] == grp]
        rows = ""
        for r in df.sort_values("cmf20", ascending=False).itertuples():
            label, color = flow_label(r.cmf20)
            lab5, col5 = flow_label(r.cmf5)
            rv = f"{r.relvol:.1f}x" if r.relvol is not None else "n/a"
            rows += (f'<tr><td><b>{r.name}</b></td><td>{r.group}</td>'
                     f'<td class="{"up" if r.chg >= 0 else "down"}">{r.chg:+.2f}%</td>'
                     f'<td>{rv}</td>'
                     f'<td><span class="mini"><div style="width:{(r.cmf20 + 1) * 50:.0f}%;background:{color}"></div></span>'
                     f'{r.cmf20:+.2f} <span class="pill" style="background:{color}">{label}</span></td>'
                     f'<td>{r.cmf5:+.2f} <span class="pill" style="background:{col5}">{lab5}</span></td></tr>')
        st.markdown('<table class="cot-table"><tr><th>Market</th><th>Group</th><th>1-day change</th>'
                    '<th>Volume vs 20-day avg</th><th>Money flow, 20 days</th><th>Money flow, 5 days</th></tr>'
                    f'{rows}</table>', unsafe_allow_html=True)
        st.caption("Money flow = Chaikin Money Flow from daily bars (-1 to +1): positive means closes have been "
                   "near the day's highs on volume (buying pressure), negative the opposite. Inflow/Outflow "
                   "labels use +/-0.10, a common rule of thumb. Futures use front-month volume, which drops "
                   "around contract rollovers and can distort the volume columns.")


flow_fragment = st.fragment(run_every=60)(flow_panel) if hasattr(st, "fragment") else flow_panel


def reference_levels(close):
    """Reference levels: averages and medians of past prices (not value estimates)."""
    if close is None or len(close) < 150:
        return []
    out = [("200-day avg", float(close.tail(200).mean()))]
    if len(close) >= 200:
        out.append(("1-year avg", float(close.tail(252).mean())))
    span = (close.index[-1] - close.index[0]).days / 365.25
    if span >= 1.5:
        out.append((f"{span:.0f}-year median", float(close.median())))
    return out


# --------------------------------------------------------------------------
# Presentation helpers
# --------------------------------------------------------------------------
def zone_of(rank, cap_t, crowd_t):
    if rank >= crowd_t:
        return "Crowded"
    if rank >= 75:
        return "Overweight"
    if rank > 25:
        return "Neutral"
    if rank > cap_t:
        return "Underweight"
    return "Capitulation"


def header_html(name, group, info):
    d = info["d_rank"]
    return (f'<div class="cot-head"><div><div class="cot-name">{name}</div>'
            f'<div class="cot-sub">{group} · {info["sector"]} · {info["unit"]}</div></div>'
            f'<div><div class="cot-rank-label">POSITIONING RANK</div>'
            f'<div class="cot-rank">{info["rank"]:.0f} / 100</div>'
            f'<div class="cot-delta {"up" if d >= 0 else "down"}">{d:+.1f} pts vs 1 week ago · '
            f'{info["date"]:%Y-%m-%d}</div></div></div>')


def oi_html(info):
    fill = "#c98a1b" if info["oi_pct"] >= 50 else "#7a9a94"
    c = info["oi_chg_4w"]
    return (f'<div class="cot-row"><span>Open interest</span><div class="cot-oi">'
            f'<div class="cot-oi-fill" style="width:{info["oi_pct"]:.0f}%;background:{fill}"></div>'
            f'<i style="left:25%"></i><i style="left:50%"></i><i style="left:75%"></i></div>'
            f'<span class="cot-oi-val">{info["oi_pct"]:.0f}% of range '
            f'<span class="{"up" if c >= 0 else "down"}">{"▲" if c >= 0 else "▼"} {c:+.1f}% 4w</span></span></div>')


def zone_html(info, cap_t, crowd_t):
    rank, active = info["rank"], zone_of(info["rank"], cap_t, crowd_t)
    bounds = [0, cap_t, 25, 75, crowd_t, 100]
    segs = "".join(
        f'<div class="zone" style="width:{bounds[i + 1] - bounds[i]}%;background:{ZONE_COLORS[z]};'
        f'opacity:{1 if z == active else .35}"></div>' for i, z in enumerate(ZONES))
    axis = "".join(f'<span style="left:{v}%">{v:g}</span>' for v in bounds)
    legend = "".join(
        f'<span class="{"on" if z == active else ""}"><b style="background:{ZONE_COLORS[z]}"></b>{z}</span>'
        for z in ZONES) + '<span><u></u>Average</span>'
    tag_left = min(max(rank, 9), 91)
    return (f'<div class="cot-box"><div class="cot-box-title">Positioning range</div>'
            f'<div class="zwrap"><div class="zonebar">{segs}</div>'
            f'<div class="zavg" style="left:{info["avg"]:.1f}%"></div>'
            f'<div class="zmark" style="left:{min(max(rank, 0.3), 99.7):.1f}%"></div>'
            f'<div class="ztag" style="left:{tag_left:.1f}%;background:{ZONE_COLORS[active]}">'
            f'Now: {active} · {rank:.0f}</div><div class="zaxis">{axis}</div></div>'
            f'<div class="zleg">{legend}</div></div>')


def stats_html(info):
    def arrow(v):
        return f'<span class="{"up" if v >= 0 else "down"}">{"▲" if v >= 0 else "▼"} {v:+.1f}%</span>'
    return (
        '<div class="stats">'
        '<div class="stat"><div class="stat-label">Longs vs shorts (share · weekly change)</div>'
        f'<div class="ls"><span>Longs</span><span><b>{info["long_share"]:.0f}%</b> {arrow(info["long_chg"])}</span></div>'
        f'<div class="ls"><span>Shorts</span><span><b>{info["short_share"]:.0f}%</b> {arrow(info["short_chg"])}</span></div></div>'
        '<div class="stat"><div class="stat-label">Avg weekly change in net % OI (12w)</div>'
        f'<div class="stat-value">{info["avg_chg_12w"]:+.2f} pp</div></div>'
        '<div class="stat"><div class="stat-label">Weeks with higher positioning (of prior 12)</div>'
        f'<div class="stat-value">{info["higher_12w"]} of 12</div></div>'
        '<div class="stat"><div class="stat-label">Crowd level (net % of open interest)</div>'
        f'<div class="stat-value">{info["crowd"]:+.1f}%</div></div></div>')


def make_chart(info, price, show_price, cap_t, crowd_t):
    s = info["series"]
    x0, x1 = s.index[0], s.index[-1]
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=s.index, y=s["rank"], mode="lines+markers", name="Net position",
        line=dict(color="#2a9d8f", width=1.6, dash="dot"), marker=dict(size=5),
        hovertemplate="%{y:.0f}/100<extra>Net position</extra>"))

    def hline(y, name, color, dash):
        fig.add_trace(go.Scatter(x=[x0, x1], y=[y, y], mode="lines", name=name,
                                 line=dict(color=color, width=1.2, dash=dash), hoverinfo="skip"))
    hline(crowd_t, "Crowded", "#c0392b", "dash")
    hline(info["avg"], "Average", "#d98e04", "dash")
    hline(cap_t, "Capitulation", "#3b6fb6", "dash")
    if info["flat"] is not None and 0 <= info["flat"] <= 100:
        hline(info["flat"], "Flat (net = 0)", "#8a8a8a", "dot")
    if show_price and price is not None and len(price):
        p = price[price.index >= x0 - pd.Timedelta(days=7)]
        fig.add_trace(go.Scatter(x=p.index, y=p.values, mode="lines", name="Price (right axis)",
                                 yaxis="y2", line=dict(color="rgba(90,130,200,.6)", width=1.2)))
        fig.update_layout(yaxis2=dict(overlaying="y", side="right", showgrid=False, tickmode="auto", nticks=6))
    fig.update_layout(
        height=340, margin=dict(l=8, r=8, t=8, b=8), hovermode="x unified",
        yaxis=dict(range=[-3, 103], ticksuffix="%"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="center", x=0.5))
    return fig


def price_line(name, unit, refs):
    price = chg = None
    if HAVE_YF:
        try:
            q = get_quotes()
            if name in q.index:
                price, chg = float(q.loc[name, "price"]), float(q.loc[name, "chg"])
        except Exception:
            pass
    if price is None:
        st.markdown('<div class="cot-price muted">Live price unavailable.</div>', unsafe_allow_html=True)
        return

    def vs(ref):
        return f"{100 * (price / ref - 1):+.1f}%"
    cls = "up" if chg >= 0 else "down"
    parts = [f'<b>{price:,.2f}</b> <span class="{cls}">{"▲" if chg >= 0 else "▼"} {chg:+.2f}%</span> '
             f'<span class="muted">{unit} · {pd.Timestamp.now():%H:%M:%S}</span>']
    if refs:
        parts.append('<span class="muted">Reference levels (price vs level):</span> ' +
                     " · ".join(f"{lab} {val:,.2f} ({vs(val)})" for lab, val in refs))
    st.markdown('<div class="cot-price">' + "<br>".join(parts) + "</div>", unsafe_allow_html=True)


price_fragment = st.fragment(run_every=60)(price_line) if hasattr(st, "fragment") else price_line

# --------------------------------------------------------------------------
# TRADE SETUPS: scans every market for several signals lining up at once
# --------------------------------------------------------------------------
TS_CSS = """
<style>
.ts-table{width:100%;border-collapse:collapse;font-size:.82rem}
.ts-table th{font-size:.68rem;letter-spacing:.1em;text-transform:uppercase;opacity:.6;text-align:left;
  padding:6px 8px;border-bottom:1px solid rgba(127,127,127,.35)}
.ts-table td{padding:8px;border-bottom:1px solid rgba(127,127,127,.18);vertical-align:top}
.ts-pill{display:inline-block;color:#fff;font-size:.7rem;font-weight:700;border-radius:5px;padding:1px 8px}
.ts-long{background:#1f9d55}.ts-short{background:#c0392b}.ts-gradeA{background:#b8860b}.ts-gradeB{background:#6b7280}
.ts-why{font-size:.72rem;opacity:.85;line-height:1.5}.ts-ok{color:#1f9d55}.ts-no{opacity:.45}
.ts-muted{opacity:.65}.ts-big{font-size:1.9rem;font-weight:800}
.ts-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:14px;margin:.4rem 0 1rem}
.ts-grid-s{grid-template-columns:repeat(auto-fill,minmax(205px,1fr))}
@media(max-width:480px){.ts-grid-s{grid-template-columns:1fr 1fr;gap:10px}.ts-mini{padding:10px 8px}}
.ts-card{background:#0f172a;color:#e2e8f0;border:1px solid #1e293b;border-radius:14px;padding:14px 16px}
.ts-card.ts-b{border-top:3px solid #22c55e}.ts-card.ts-s{border-top:3px solid #ef4444}
.ts-top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.ts-name{font-weight:800;font-size:1.05rem}.ts-sub{font-size:.74rem;color:#94a3b8;margin-top:2px}
.ts-ring{--c:#22c55e;width:50px;height:50px;border-radius:50%;flex:none;display:grid;place-items:center;
  background:conic-gradient(var(--c) calc(var(--p)*1%),#1e293b 0)}
.ts-ring span{width:38px;height:38px;border-radius:50%;background:#0f172a;display:grid;place-items:center;
  font-weight:800;font-size:.85rem}
.ts-sig{display:flex;align-items:center;gap:10px;margin:10px 0 8px}
.ts-sig .ts-price{font-size:1.25rem;font-weight:800}
.ts-levels{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;font-size:.82rem;font-weight:700}
.ts-levels span{display:block;font-size:.62rem;letter-spacing:.08em;text-transform:uppercase;color:#94a3b8;font-weight:600}
.ts-card details{margin-top:10px;font-size:.74rem;color:#cbd5e1}.ts-card summary{cursor:pointer;color:#94a3b8}
.ts-card .ts-ok{color:#4ade80}.ts-card .ts-no{color:#64748b}
.ts-mini{background:#0f172a;color:#e2e8f0;border:1px solid #1e293b;border-radius:14px;padding:12px 14px;text-align:center}
.ts-mini .ts-name{font-size:.95rem;text-align:left}.ts-mini .ts-row{display:flex;justify-content:space-between;align-items:baseline}
.ts-up{color:#4ade80}.ts-dn{color:#f87171}.ts-neu{color:#fbbf24}
.ts-lab{font-weight:800;font-size:1rem;margin-top:-2px}.ts-cnt{font-size:.7rem;color:#94a3b8}
.ts-why-d{margin-top:8px;text-align:left;font-size:.74rem;color:#cbd5e1;line-height:1.55}.ts-why-d summary{cursor:pointer;color:#94a3b8}
.ts-mini .ts-no{color:#fb7185!important}.ts-mini .ts-ok{color:#4ade80!important}.ts-mini .ts-neu{color:#fbbf24}
.ts-h{font-size:.72rem;letter-spacing:.12em;text-transform:uppercase;opacity:.65;margin:.9rem 0 .2rem;font-weight:700}
</style>
"""


TS_UNIVERSE, TS_SECTORS = eng.UNIVERSE, eng.SECTORS
TS_SIDE, TS_KIND = eng.SIDE, eng.KIND
ts_px, ts_fx_themes, ts_scan = eng.px, eng.fx_themes, eng.scan
ts_fmt, ts_backtest, ts_history_states = eng.fmt, eng.backtest, eng.history_states


@st.cache_data(ttl=300, show_spinner="Loading prices for every market...")
def ts_get_prices(tickers: tuple) -> dict:
    return eng.get_prices(tickers)


@st.cache_data(ttl=3600, show_spinner=False)
def ts_get_history(ticker: str) -> pd.DataFrame:
    return eng.get_history(ticker)


@st.cache_data(ttl=3600, show_spinner=False)
def ts_get_cot() -> dict:
    """Funds' (managed money) positioning rank and its change over about 2 weeks, from the CFTC data above."""
    grp, _ = get_group("Managed Money", 2)
    out = {}
    for name, i in grp.items():
        s = i["series"]["rank"]
        j = s.index.get_indexer([s.index[-1] - pd.Timedelta(days=14)], method="nearest")[0]
        out[name] = dict(rank=float(i["rank"]), d_rank_2w=float(s.iloc[-1] - s.iloc[j]), date=i["date"])
    return out


# --------------------------------------------------------------------------
# Prices and indicators
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The rules
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Track record (price and flow part only)
# --------------------------------------------------------------------------


def ts_gauge(net: float) -> str:
    """Half-circle gauge from bearish (left, red) to bullish (right, green) with a needle."""
    import math
    cx, cy, r = 70, 68, 54
    cols = ["#ef4444", "#f97316", "#eab308", "#84cc16", "#22c55e"]
    arcs = []
    for k, col in enumerate(cols):
        a1, a2 = math.radians(180 - k * 36), math.radians(180 - (k + 1) * 36 + 1.5)
        x1, y1, x2, y2 = cx + r * math.cos(a1), cy - r * math.sin(a1), cx + r * math.cos(a2), cy - r * math.sin(a2)
        arcs.append(f'<path d="M{x1:.1f} {y1:.1f} A{r} {r} 0 0 1 {x2:.1f} {y2:.1f}" stroke="{col}" stroke-width="9" '
                    f'fill="none" stroke-linecap="butt"/>')
    th = math.radians(180 - (net + 1) / 2 * 180)
    nx, ny = cx + (r - 10) * math.cos(th), cy - (r - 10) * math.sin(th)
    return (f'<svg viewBox="0 0 140 80" width="132" height="76">{"".join(arcs)}'
            f'<line x1="{cx}" y1="{cy}" x2="{nx:.1f}" y2="{ny:.1f}" stroke="#f8fafc" stroke-width="3" stroke-linecap="round"/>'
            f'<circle cx="{cx}" cy="{cy}" r="5" fill="#f8fafc"/></svg>')


def ts_tone(label: str) -> str:
    return "ts-up" if "ullish" in label else "ts-dn" if "earish" in label else "ts-neu"


def ts_mini_card(o: dict, setup_tag: str = "") -> str:
    chg_cls = "ts-up" if o["chg"] >= 0 else "ts-dn"
    why = "<br>".join(f'<span class="{"ts-ok" if v > 0 else "ts-no" if v < 0 else "ts-neu"}">'
                      f'{"&#9650;" if v > 0 else "&#9660;" if v < 0 else "&#9679;"} {t}</span>' for t, v in o.get("items", []))
    return (f'<div class="ts-mini"><div class="ts-row"><span class="ts-name">{o["name"]}</span>'
            f'<span class="{chg_cls}" style="font-size:.78rem;font-weight:700">{o["chg"]:+.2f}%</span></div>'
            f'<div class="ts-row"><span class="ts-sub">{ts_px(o["price"])}</span>{setup_tag}</div>'
            f'{ts_gauge(o["net"])}<div class="ts-lab {ts_tone(o["label"])}">{o["label"]}</div>'
            f'<div class="ts-cnt">{o["bull"]} bullish &middot; {o["bear"]} bearish &middot; of {o["total"]} indicators</div>'
            f'<details class="ts-why-d"><summary>Why: see each indicator</summary>{why}</details></div>')


def ts_setup_card(s: dict) -> str:
    buy = s["side"] == "long"
    ring_col = "#22c55e" if s["score"] >= 90 else "#eab308" if s["score"] >= 75 else "#f97316"
    why = "<br>".join(f'<span class="ts-{"ok" if m else "no"}">{"&#10003;" if m else "&#10007;"} {t}</span>'
                      for t, m, _ in s["factors"] if m is not None)
    return (f'<div class="ts-card {"ts-b" if buy else "ts-s"}"><div class="ts-top"><div>'
            f'<div class="ts-name">{s["market"]}</div><div class="ts-sub">{s["sector"]} &middot; {TS_KIND[s["kind"]]}</div></div>'
            f'<div class="ts-ring" style="--p:{s["score"]};--c:{ring_col}"><span>{s["score"]}</span></div></div>'
            f'<div class="ts-sig"><span class="ts-pill ts-{s["side"]}">{TS_SIDE[s["side"]]}</span>'
            f'<span class="ts-price">{ts_px(s["price"])}</span><span class="ts-sub">grade {s["grade"]}</span></div>'
            f'<div class="ts-levels"><div><span>Reference</span>{ts_px(s["price"])}</div>'
            f'<div><span>Stop</span>{ts_px(s["stop"])}</div><div><span>Target</span>{ts_px(s["target"])}</div>'
            f'<div><span>Risk/reward</span>1:{s["rr"]:.1f}</div></div>'
            f'<details><summary>Why: {s["met"]} of {s["avail"]} conditions</summary>{why}</details></div>')


def ts_watch_load() -> list:
    names = []
    try:
        v = st.query_params.get("watch")
        if isinstance(v, str):
            names = [x for x in v.split("|") if x]
    except Exception:
        pass
    if not names:
        try:
            names = json.loads(Path("watchlist.json").read_text())
        except Exception:
            names = ["Gold", "S&P 500", "Bitcoin"]
    return names


def ts_watch_save(names: list) -> None:
    try:
        st.query_params["watch"] = "|".join(names)
    except Exception:
        pass
    try:
        Path("watchlist.json").write_text(json.dumps(names))
    except Exception:
        pass


def ts_ledger_section(prices: dict) -> None:
    """Paper account built by the background worker: every live setup becomes a simulated trade."""
    st.markdown('<div class="ts-h">Paper account &middot; live track record (virtual money)</div>', unsafe_allow_html=True)
    rows = eng.ledger_load()
    if not rows:
        st.info("No paper trades yet. The background worker (GitHub Actions) opens one simulated trade for every new "
                "setup and follows it to its stop, target or time limit. The first ones appear after its next run "
                "following a live setup.")
        return
    df = eng.ledger_frame(rows)
    done = df[df["status"].isin(eng.CLOSED)].sort_values("exit_date")
    act = df[df["status"].isin(eng.ACTIVE)]
    equity = eng.START_EQUITY + float(done["pnl"].sum())
    n = len(done)
    wins = int((done["r"] > 0).sum())
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Account value", f"${equity:,.0f}", f"{(equity / eng.START_EQUITY - 1) * 100:+.2f}%")
    c2.metric("Closed trades", n)
    c3.metric("Winning", f"{wins / n * 100:.0f}%" if n else "n/a")
    c4.metric("Average result", f"{done['r'].mean():+.2f}R" if n else "n/a")
    c5.metric("Active trades", len(act))
    if n >= 2:
        curve = done.assign(equity=eng.START_EQUITY + done["pnl"].cumsum()).set_index("exit_date")["equity"]
        st.line_chart(curve, height=180)
    if len(act):
        out = []
        for _, r in act.iterrows():
            sgn = 1 if r["side"] == "long" else -1
            if r["status"] == "open" and pd.notna(r["entry"]):
                px_ = prices.get(next((m["ticker"] for m in TS_UNIVERSE if m["name"] == r["market"]), None))
                risk = abs(r["ref_price"] - r["stop"])
                now_r = f"{(float(px_['Close'].iloc[-1]) - r['entry']) * sgn / risk:+.2f}R" if px_ is not None and risk > 0 else "n/a"
                info = f"{ts_px(r['entry'])} &middot; day {int(r['bars']) if pd.notna(r['bars']) else 0} &middot; {now_r}"
            else:
                info = "enters at the next daily open"
            out.append(f"<tr><td>{r['market']}</td><td>{TS_SIDE[r['side']]}</td><td>{TS_KIND[r['kind']]}</td>"
                       f"<td>{info}</td><td>{ts_px(r['stop'])}</td><td>{ts_px(r['target'])}</td></tr>")
        st.markdown('<table class="ts-table"><tr><th>Market</th><th>Side</th><th>Setup</th><th>Entry / progress / now</th>'
                    f'<th>Stop</th><th>Target</th></tr>{"".join(out)}</table>', unsafe_allow_html=True)
    if n:
        lab = {"target": "Target hit", "stop": "Stop hit", "expired": "Time limit"}
        rec = []
        for _, r in done.tail(15).iloc[::-1].iterrows():
            cls = "ts-up" if r["r"] > 0 else "ts-dn"
            rec.append(f"<tr><td>{r['exit_date']}</td><td>{r['market']}</td><td>{TS_SIDE[r['side']]}</td>"
                       f"<td>{lab[r['status']]}</td><td class=\"{cls}\">{r['r']:+.2f}R</td>"
                       f"<td class=\"{cls}\">{r['pnl']:+,.0f}</td></tr>")
        with st.expander(f"Recent closed trades ({n} in total) and results by setup type"):
            st.markdown('<table class="ts-table"><tr><th>Closed</th><th>Market</th><th>Side</th><th>How it ended</th>'
                        f'<th>Result</th><th>Profit/loss $</th></tr>{"".join(rec)}</table>', unsafe_allow_html=True)
            grp = []
            for (k, sd), g in done.groupby(["kind", "side"]):
                grp.append(f"<tr><td>{TS_KIND[k]}</td><td>{TS_SIDE[sd]}</td><td>{len(g)}</td>"
                           f"<td>{(g['r'] > 0).mean() * 100:.0f}%</td><td>{g['r'].mean():+.2f}R</td></tr>")
            st.markdown('<table class="ts-table"><tr><th>Setup</th><th>Side</th><th>Trades</th><th>Winning</th>'
                        f'<th>Average</th></tr>{"".join(grp)}</table>', unsafe_allow_html=True)
    st.caption(f"Simulation with virtual money: ${eng.START_EQUITY:,.0f} start, ${eng.RISK_PER_TRADE:,.0f} risked per "
               f"trade (1R = the distance to the stop). Entry at the next daily open after the signal, exit at the stop or "
               f"target, or after {eng.MAX_HOLD_BARS} trading days. If one day touches both levels the stop counts. No "
               "costs or slippage. Several trades often move together (for example many USD pairs), so results are "
               "lumpier than the trade count suggests. With few trades the numbers mean little. Not real trading and "
               "not advice.")


def ts_panel(p: dict) -> None:
    tickers = tuple(m["ticker"] for m in TS_UNIVERSE if m["sector"] in p["sectors"])
    prices = ts_get_prices(tickers)
    if not prices:
        st.error("No price data could be loaded (Yahoo Finance unreachable). Check your internet connection.")
        return
    cot = ts_get_cot()
    if not cot:
        st.warning("CFTC positioning data could not be loaded, so setups use price and money flow only.")
    setups, near = ts_scan(prices, cot, p)
    outs = eng.outlooks(prices, cot, p["completed_only"])

    # -- market outlook: every scanned market, grouped by sector
    pool = [o for o in outs.values() if o["sector"] in p["sectors"]]
    nb = sum("ullish" in o["label"] for o in pool)
    nr = sum("earish" in o["label"] for o in pool)
    st.markdown('<div class="ts-h">Market outlook &middot; all scanned markets</div>', unsafe_allow_html=True)
    if pool:
        st.markdown(f'<span class="ts-big">{len(pool)}</span> <span class="ts-muted">markets &middot; {nb} bullish or leaning '
                    f'bullish &middot; {nr} bearish or leaning bearish &middot; {len(pool) - nb - nr} neutral</span>',
                    unsafe_allow_html=True)
        view = st.radio("Show markets that are", ["All", "Bullish", "Bearish", "Neutral"], horizontal=True)
        keep = {"All": lambda o: True, "Bullish": lambda o: "ullish" in o["label"],
                "Bearish": lambda o: "earish" in o["label"], "Neutral": lambda o: o["label"] == "Neutral"}[view]
        for sec in TS_SECTORS:
            grp = sorted((o for o in pool if o["sector"] == sec and keep(o)), key=lambda o: (-o["net"], o["name"]))
            if grp:
                st.markdown(f'<div class="ts-sub" style="margin-top:.6rem;font-weight:700">{sec} &middot; {len(grp)}</div>'
                            '<div class="ts-grid ts-grid-s">' + "".join(ts_mini_card(o) for o in grp) + "</div>",
                            unsafe_allow_html=True)
        st.caption("Each gauge counts how many of up to 9 simple indicators (trend, momentum, money flow, funds) lean "
                   "bullish or bearish; open 'Why' on a card to see them. Strongest first within each sector. It "
                   "describes current conditions, not a forecast.")
    else:
        st.info("No market data for the selected sectors.")

    # -- live setups with filters
    n_long = sum(s["side"] == "long" for s in setups)
    bars = "completed daily bars" if p["completed_only"] else "including today's partial bar"
    st.markdown('<div class="ts-h">Live setups</div>', unsafe_allow_html=True)
    st.markdown(f'<span class="ts-big">{len(setups)}</span> <span class="ts-muted">live setups &middot; {n_long} buy, '
                f'{len(setups) - n_long} sell &middot; {len(prices)} markets scanned &middot; {bars}</span>',
                unsafe_allow_html=True)
    c1, c2, c3 = st.columns([2, 2, 2])
    with c1:
        side_f = st.radio("Direction", ["All", "Buy", "Sell"], horizontal=True)
    with c2:
        min_score = st.slider("Minimum score", 60, 100, 60, step=5)
    with c3:
        sort_f = st.selectbox("Sort by", ["Score", "Market name", "Sector"])
    shown = [s for s in setups if s["score"] >= min_score
             and (side_f == "All" or TS_SIDE[s["side"]] == side_f.upper())]
    shown.sort(key=(lambda s: (-s["score"], s["market"])) if sort_f == "Score"
               else (lambda s: s["market"]) if sort_f == "Market name" else (lambda s: (s["sector"], -s["score"])))
    if not setups:
        st.info("No market meets the rules right now. That is normal: setups need several things to line up.")
    elif not shown:
        st.info("No setup matches these filters.")
    else:
        st.markdown('<div class="ts-grid">' + "".join(ts_setup_card(s) for s in shown) + "</div>",
                    unsafe_allow_html=True)
        theme = ts_fx_themes(setups)
        if theme:
            st.info("Several FX setups share one currency, so they are really one idea, not separate ones: " + theme + ". "
                    "Taking all of them multiplies the same risk.")
        st.caption("Score = the share of measurable conditions met (grade A = all, B = one short). Stop and Target are "
                   "reference levels 2 and 3 average daily ranges (ATR) from the last price, giving a 1:1.5 "
                   "risk/reward. If price goes through the stop, the setup's idea is wrong. They are not orders or advice.")

    # -- watchlist
    st.markdown('<div class="ts-h">My watchlist</div>', unsafe_allow_html=True)
    all_names = sorted(outs)
    default = [n for n in ts_watch_load() if n in outs]
    picked = st.multiselect("Markets to watch", all_names, default=default)
    if picked != default:
        ts_watch_save(picked)
    if picked:
        live = {s["market"]: s for s in setups}
        cards = []
        for n in picked:
            tag = ""
            if n in live:
                sd = live[n]
                tag = f'<span class="ts-pill ts-{sd["side"]}">{TS_SIDE[sd["side"]]} setup</span>'
            cards.append(ts_mini_card(outs[n], tag))
        st.markdown('<div class="ts-grid ts-grid-s">' + "".join(cards) + "</div>", unsafe_allow_html=True)
    else:
        st.caption("Pick markets above to keep them in view here. The list is remembered in this page's address.")
    ts_ledger_section(prices)
    if near:
        with st.expander(f"Almost there ({len(near)}): one condition short"):
            st.markdown("".join(
                f'<div class="ts-why"><b>{n["market"]}</b> &middot; {TS_SIDE[n["side"]]} &middot; {TS_KIND[n["kind"]].lower()} &middot; '
                f'{n["met"]} of {n["avail"]}. Missing: {"; ".join(n["missing"]) or "n/a"}</div>' for n in near),
                unsafe_allow_html=True)
    with st.expander("Track record of the rules (price and money-flow part only)"):
        names = [m["name"] for m in TS_UNIVERSE if m["ticker"] in prices]
        c1, c2, c3 = st.columns(3)
        with c1:
            sel = st.selectbox("Market", names)
        with c2:
            kind = {v: k for k, v in TS_KIND.items()}[st.selectbox("Setup type", list(TS_KIND.values()))]
        with c3:
            hz = st.selectbox("Hold for (trading days)", [10, 5, 20])
        tk = next(m["ticker"] for m in TS_UNIVERSE if m["name"] == sel)
        try:
            h = ts_get_history(tk).iloc[200:]
            lg, sh = ts_history_states(h, kind)
            rows = []
            for lab, st_, short in (("Buy", lg, False), ("Sell", sh, True)):
                b = ts_backtest(h["Close"], st_, hz, short)
                rows.append(f"<tr><td>{lab}</td><td>{b['n']}</td><td>{ts_fmt(b['hit'], '.0f', '%')}</td>"
                            f"<td>{ts_fmt(b['mean'], '+.2f', '%')}</td><td>{ts_fmt(b['base'], '+.2f', '%')}</td></tr>")
            st.markdown('<table class="ts-table"><tr><th>Side</th><th>New signals</th><th>Winning</th>'
                        f'<th>Average return</th><th>Average of all days</th></tr>{"".join(rows)}</table>',
                        unsafe_allow_html=True)
            st.caption("About 4 years of daily history, each new signal held for the chosen days, no costs or "
                       "slippage, positioning data not included (only its price and flow conditions). With under about "
                       "20 signals the numbers are mostly noise. A market that trended hard over these years (gold, for example) "
                       "flatters trend rules on its winning side. Compare 'Average return' with 'Average of all days': "
                       "a rule only has value if it beats that. Past behaviour does not predict the future.")
        except Exception as e:
            st.info(f"Could not build the track record ({type(e).__name__}).")
    st.caption(f"Last checked {dt.datetime.now():%H:%M:%S}. Prices: Yahoo Finance (delayed). Positioning: CFTC, "
               "managed money, updated twice a week.")


ts_frag = st.fragment(run_every=120)(ts_panel) if hasattr(st, "fragment") else ts_panel


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------
st.set_page_config(page_title="Commodity Positioning Monitor", page_icon="📊", layout="wide",
                   initial_sidebar_state="auto")
st.markdown(CSS, unsafe_allow_html=True)
st.markdown(TS_CSS, unsafe_allow_html=True)

st.sidebar.header("Settings")
years = st.sidebar.slider("Lookback window (years)", 1, 5, 2)
crowd_t = st.sidebar.slider("Crowded at or above", 76, 99, 90)
cap_t = st.sidebar.slider("Capitulation at or below", 1, 24, 10)
show_price = st.sidebar.checkbox("Show price on charts", value=True)
show_indicators = st.sidebar.checkbox("Show market indicators", value=True)
infl_manual = st.sidebar.number_input("Inflation % for the real rate (only used if online CPI data fails; 0 = off)",
                                      min_value=0.0, max_value=15.0, value=0.0, step=0.1)
show_flow = st.sidebar.checkbox("Show money flow", value=True)
show_ts = st.sidebar.checkbox("Show trade setups", value=True)
ts_need = st.sidebar.slider("Trade setups: minimum conditions met", 3, 5, 4)
ts_trend = st.sidebar.checkbox("Trade setups: trend continuation", value=True)
ts_rev = st.sidebar.checkbox("Trade setups: trend reversal", value=True)
ts_completed = st.sidebar.checkbox("Trade setups: completed daily bars only", value=True)
sort_by = st.sidebar.selectbox("Sort cards by", [
    "Default order", "Rank: high to low", "Rank: low to high", "Biggest weekly move", "A to Z"])
if st.sidebar.button("Refresh data now"):
    st.cache_data.clear()

group = st.radio("Trader group", list(GROUPS), horizontal=True)
st.caption(GROUP_NOTE[group])
data, failed = get_group(group, years)
if not data:
    st.error("Could not download CFTC data. Check your internet connection and try "
             "'Refresh data now'. (If it persists, the CFTC site may be down.)")
    st.stop()
if failed:
    st.warning(f"Some years could not be downloaded ({', '.join(map(str, failed))}); "
               "history may be shorter than requested.")

latest = max(i["date"] for i in data.values())
left, right = st.columns([4, 1])
left.title("Commodity Positioning Monitor")
right.markdown(f'<div class="pill-date">Data as of {latest:%d %b %Y}</div>', unsafe_allow_html=True)
st.caption("CFTC Commitments of Traders · published twice a week since 16 Dec 2026 (Monday data on "
           "Wednesday, Wednesday data on Friday, 3:30pm ET) · "
           f"rank = where net position (as % of open interest) sits in its {years}-year range")

# ---- alerts ----
alerts = []
for n, i in data.items():
    z = zone_of(i["rank"], cap_t, crowd_t)
    if z in ("Crowded", "Capitulation"):
        alerts.append(f"**{n}**: {z.lower()} ({i['rank']:.0f}/100)")
    if abs(i["d_rank"]) >= 12:
        alerts.append(f"**{n}**: rank moved {i['d_rank']:+.1f} pts in a week")
if alerts:
    st.warning("**Alerts**\n\n" + "\n".join(f"- {a}" for a in alerts))
else:
    st.success("No extremes or unusually large weekly moves right now.")

# ---- trade setups ----
if show_ts:
    st.subheader("Trade setups")
    if HAVE_YF:
        st.caption("Scans every market on this page for several signals lining up at once: trend, price turn, money "
                   "flow and what the big players (funds) are doing. Setups are rare on purpose. A screening tool, "
                   "not advice or a promise of profit.")
        ts_sectors = st.multiselect("Markets scanned", TS_SECTORS, default=TS_SECTORS)
        ts_frag(dict(need=ts_need, trend=ts_trend, reversal=ts_rev, completed_only=ts_completed,
                     crowd_t=crowd_t, cap_t=cap_t, sectors=tuple(ts_sectors)))
    else:
        st.info("Install the price package to use trade setups: pip install yfinance, then restart.")

# ---- market indicators ----
if show_indicators:
    st.subheader("Market indicators")
    if HAVE_YF:
        ind_hist = {}
        try:
            ind_hist = get_indicator_history()
        except Exception as e:
            st.warning(f"Could not load indicator history ({type(e).__name__}). Live values may still appear.")
        # extra, non-Yahoo series
        real_note = ""
        try:
            rs, rdetail, real_note, rparts = get_real_rates(float(infl_manual))
        except Exception as e:
            rs, rdetail, real_note, rparts = None, "", f"Real interest rate: could not be calculated ({type(e).__name__}).", None
        if rs is not None:
            ind_hist["REAL"] = rs
            ind_hist["_REAL_DETAIL"] = rdetail
            ind_hist["_REAL_PARTS"] = rparts
        cb, cbmsg = load_cb_net()
        if cb is not None:
            ind_hist["CBGOLD"] = cb
            cb_note = ("Central banks: monthly net gold purchases from cb_gold_net.csv (World Gold Council data). "
                       "Positive = net buying. There is no live feed: the WGC publishes each month's figure in the "
                       "first week of the next month, so the newest month here is always about a month old. "
                       "Add a row to the file when each new report comes out.")
        elif cbmsg == "missing":
            cb_note = ("Central banks: put cb_gold_net.csv next to this script with two columns, date and net_tonnes "
                       "(positive = net buying), taking each month's figure from the World Gold Council's monthly "
                       "central bank statistics update.")
        else:
            cb_note = f"Central banks: {cbmsg}"
        ind_fragment(ind_hist)
        ind_range = st.radio("Chart range", ["3M", "6M", "1Y", "2Y"], index=2, horizontal=True, key="ind_range")
        indicator_charts(ind_hist, {"3M": 91, "6M": 182, "1Y": 365, "2Y": 730}[ind_range])
        st.caption("Stock market, yields, dollar and VIX: Yahoo Finance via yfinance, typically delayed 10-15 min; "
                   "values refresh every 60 s. VIX regimes are common rules of thumb, not official thresholds. "
                   "Gold itself is in the Metals cards below.")
        st.caption(real_note)
        st.caption(cb_note)
    else:
        st.info("Install the price package to see market indicators: pip install yfinance, then restart.")

# ---- money flow ----
if show_flow:
    st.subheader("Money flow")
    if HAVE_YF:
        st.caption("Where money appears to be moving. Currencies have no central volume, so FX flow here is "
                   "inferred from price moves across 28 pairs (a strength meter), not measured money. The "
                   "volume view uses real reported volume where it exists. Yahoo Finance data: FX and crypto "
                   "are near real time, futures are typically delayed 10-15 min. Not financial advice.")
        flow_fragment()
    else:
        st.info("Install the price package to see money flow: pip install yfinance, then restart.")

# ---- overview table (all sectors) ----
st.subheader("Overview")
rows = ""
for n, i in sorted(data.items(), key=lambda kv: -kv[1]["rank"]):
    z = zone_of(i["rank"], cap_t, crowd_t)
    c = ZONE_COLORS[z]
    d = i["d_rank"]
    rows += (f'<tr><td><b>{n}</b></td><td>{i["sector"]}</td>'
             f'<td><span class="mini"><div style="width:{i["rank"]:.0f}%;background:{c}"></div></span>{i["rank"]:.0f}</td>'
             f'<td><span class="pill" style="background:{c}">{z}</span></td>'
             f'<td class="{"up" if d >= 0 else "down"}">{d:+.1f}</td>'
             f'<td>{i["crowd"]:+.1f}%</td><td>{i["net"]:,}</td></tr>')
st.markdown('<table class="cot-table"><tr><th>Market</th><th>Sector</th><th>Rank</th><th>Zone</th>'
            f'<th>Wk change (pts)</th><th>Net % OI</th><th>Net contracts</th></tr>{rows}</table>',
            unsafe_allow_html=True)
summary = pd.DataFrame([{"market": n, "sector": i["sector"], "as_of": i["date"].date(),
                         "rank": round(i["rank"], 1), "zone": zone_of(i["rank"], cap_t, crowd_t),
                         "weekly_rank_change": round(i["d_rank"], 1), "net_pct_oi": round(i["crowd"], 2),
                         "net_contracts": i["net"], "long_share_pct": round(i["long_share"], 1)}
                        for n, i in data.items()])
st.download_button("Download overview as CSV", summary.to_csv(index=False), f"cot_overview_{latest:%Y%m%d}.csv")

with st.expander("How to read this"):
    st.markdown(
        "- **Positioning rank (0-100):** where the group's net position (longs minus shorts, as a share of "
        "open interest) sits between its lowest and highest reading in the lookback window. 100 means the most "
        "bullish positioning of the window, 0 the most bearish.\n"
        "- **Zones:** Capitulation (very low), Underweight, Neutral (25-75), Overweight, Crowded (very high). "
        "Thresholds for the outer zones are adjustable in the sidebar.\n"
        "- **Chart lines:** *Average* is the window's mean rank. *Flat* is the rank at which net position is "
        "exactly zero (only shown if zero falls inside the window range).\n"
        "- **Open interest:** where total open contracts sit in their window range, and the 4-week change.\n"
        "- **Longs vs shorts:** each side's share of gross positions, and its week-on-week change in contracts.\n"
        "- **Crowd level:** net position as % of open interest. **Weeks with higher positioning:** how many of "
        "the prior 12 weeks had a higher net % OI than now.\n"
        "- Extremes show how stretched positioning is, not where price goes next. They can persist for months.")

# ---- cards ----
hist = {}
if HAVE_YF:
    try:
        start = (dt.date.today() - dt.timedelta(days=max(years, 2) * 365 + 30)).isoformat()
        hist = get_all_history(start)
    except Exception as e:
        st.warning(f"Could not load price history ({e}). Positioning is unaffected.")
else:
    st.info("Install the price package for live prices: pip install yfinance, then restart.")

sector = st.radio("Sector", SECTORS, horizontal=True)
items = [(n, i) for n, i in data.items() if i["sector"] == sector]
if sort_by == "Rank: high to low":
    items.sort(key=lambda kv: -kv[1]["rank"])
elif sort_by == "Rank: low to high":
    items.sort(key=lambda kv: kv[1]["rank"])
elif sort_by == "Biggest weekly move":
    items.sort(key=lambda kv: -abs(kv[1]["d_rank"]))
elif sort_by == "A to Z":
    items.sort(key=lambda kv: kv[0])

for name, info in items:
    with st.container(border=True):
        st.markdown(header_html(name, group, info), unsafe_allow_html=True)
        st.markdown(oi_html(info), unsafe_allow_html=True)
        st.markdown(zone_html(info, cap_t, crowd_t), unsafe_allow_html=True)
        st.markdown(stats_html(info), unsafe_allow_html=True)
        st.plotly_chart(make_chart(info, hist.get(info["ticker"]), show_price, cap_t, crowd_t),
                        config={"scrollZoom": True, "displaylogo": False},
                        key=f"chart_{group}_{name}")
        st.caption("Scroll = zoom · drag = pan · double-click = reset")
        price_fragment(name, info["unit"], reference_levels(hist.get(info["ticker"])))

st.caption("Data: CFTC Commitments of Traders (disaggregated, futures only); prices: Yahoo Finance, "
           "typically delayed 10-15 min. Reference levels are averages of past prices. "
           "Educational research, not financial advice.")

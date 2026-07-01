"""theWatcher yfinance relay — runs on a clean (home/residential) IP.

Yahoo blocks datacenter IPs (Railway), but serves residential ones, so this tiny
service runs the real yfinance library on a home box and theWatcher's Railway app
calls it. It's the free path to TSX price history + fundamentals.

Protect it with RELAY_TOKEN (sent as the X-Relay-Token header). Exposed to the
internet only via Tailscale Funnel, never a raw port-forward.
"""
from __future__ import annotations

import datetime as dt
import os
import traceback
from typing import Any

import yfinance as yf
from fastapi import FastAPI, Header, HTTPException, status

app = FastAPI(title="theWatcher yfinance relay", version="0.4.0")
TOKEN = os.environ.get("RELAY_TOKEN", "")
YF_VERSION = getattr(yf, "__version__", "?")


def _auth(token: str) -> None:
    if not TOKEN or token != TOKEN:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad or missing relay token")


def _ticker(symbol: str) -> Any:
    # curl_cffi (Chrome impersonation) helps yfinance dodge Yahoo's bot checks.
    try:
        from curl_cffi import requests as cffi

        return yf.Ticker(symbol, session=cffi.Session(impersonate="chrome"))
    except Exception:  # noqa: BLE001
        return yf.Ticker(symbol)


def _extract_closes(df: Any) -> list[dict]:
    """Pull [{date, close}] out of a yfinance frame, tolerating MultiIndex cols."""
    points: list[dict] = []
    if df is None or getattr(df, "empty", True):
        return points
    cols = df.columns
    close = None
    if getattr(cols, "nlevels", 1) > 1:
        for c in cols:
            if str(c[0]).lower() == "close":
                close = df[c]
                break
    if close is None and "Close" in df.columns:
        close = df["Close"]
    if close is None and "Adj Close" in df.columns:
        close = df["Adj Close"]
    if close is None:
        return points
    for idx, val in close.dropna().items():
        if val == val:  # not NaN
            date = idx.date().isoformat() if hasattr(idx, "date") else str(idx)[:10]
            points.append({"date": date, "close": round(float(val), 4)})
    return points


def _epoch_to_iso(v: Any) -> str | None:
    """yfinance dates in .info are UNIX epoch seconds; normalize to YYYY-MM-DD."""
    try:
        return dt.datetime.utcfromtimestamp(int(v)).date().isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _div_yield_pct(info: dict) -> float | None:
    """Dividend yield as a PERCENT, robust across yfinance versions. Prefer
    dividendRate / price (unambiguous); fall back to dividendYield (modern
    yfinance already returns it in percent — the old `*100 if <1` heuristic
    100x'd genuine sub-1% yields)."""
    rate = info.get("dividendRate") or info.get("trailingAnnualDividendRate")
    price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
    if isinstance(rate, (int, float)) and isinstance(price, (int, float)) and price:
        return round(rate / price * 100, 4)
    dy = info.get("dividendYield")
    return round(float(dy), 4) if isinstance(dy, (int, float)) else None


def _dividends_block(t: Any, info: dict) -> dict:
    """Yield/payout/ex-date + a short ex-div history from yfinance."""
    history: list[dict] = []
    try:
        s = t.dividends  # pandas Series indexed by date -> amount
        if s is not None and not getattr(s, "empty", True):
            for idx, val in s.tail(40).items():
                if val == val:  # not NaN
                    date = idx.date().isoformat() if hasattr(idx, "date") else str(idx)[:10]
                    history.append({"date": date, "amount": round(float(val), 6)})
    except Exception:  # noqa: BLE001
        pass
    pr = info.get("payoutRatio")
    return {
        "yield": _div_yield_pct(info),
        "rate": info.get("dividendRate"),
        "trailing_rate": info.get("trailingAnnualDividendRate"),
        "payout_ratio": (round(pr * 100, 2) if isinstance(pr, (int, float)) else None),
        "ex_date": _epoch_to_iso(info.get("exDividendDate")),
        "pay_date": _epoch_to_iso(info.get("lastDividendDate")),
        "five_year_avg_yield": info.get("fiveYearAvgDividendYield"),
        "history": history,
    }


def _earnings_block(t: Any) -> dict:
    """Upcoming earnings date(s) from the calendar, falling back to get_earnings_dates()."""
    next_dates: list[str] = []
    try:
        cal = t.calendar or {}
        ed = cal.get("Earnings Date") if isinstance(cal, dict) else None
        if isinstance(ed, list):
            next_dates = [str(d)[:10] for d in ed]
        elif ed is not None:
            next_dates = [str(ed)[:10]]
    except Exception:  # noqa: BLE001
        pass
    if not next_dates:
        try:
            edf = t.get_earnings_dates(limit=8)
            if edf is not None and not getattr(edf, "empty", True):
                tz = getattr(edf.index, "tz", None)
                now = dt.datetime.now(tz=tz) if tz else dt.datetime.now()
                future = [i for i in edf.index if i >= now]
                picked = future[:3] or list(edf.index)[:3]
                next_dates = [d.date().isoformat() for d in picked]
        except Exception:  # noqa: BLE001
            pass
    return {"next_date": next_dates[0] if next_dates else None, "next_dates": next_dates}


@app.get("/health")
def health() -> dict:
    return {"ok": True, "yfinance": YF_VERSION}


@app.get("/debug")
def debug(symbol: str = "AAPL", x_relay_token: str = Header(default="")) -> dict:
    """Surface why yfinance might be returning nothing (version, cffi, traceback)."""
    _auth(x_relay_token)
    res: dict = {"yfinance": YF_VERSION}
    try:
        import curl_cffi

        res["curl_cffi"] = getattr(curl_cffi, "__version__", True)
    except Exception as exc:  # noqa: BLE001
        res["curl_cffi"] = f"unavailable: {exc}"
    try:
        df = _ticker(symbol).history(period="1mo", interval="1d", auto_adjust=True)
        res["history_rows"] = 0 if df is None else int(len(df))
        res["history_cols"] = [str(c) for c in df.columns][:8] if df is not None else None
    except Exception:  # noqa: BLE001
        res["history_error"] = traceback.format_exc()[-1200:]
    return res


@app.get("/daily")
def daily(symbol: str, x_relay_token: str = Header(default="")) -> dict:
    """Full daily history: {symbol, points:[{date, close}]} (adjusted close)."""
    _auth(x_relay_token)
    err = None
    points: list[dict] = []
    try:
        df = _ticker(symbol).history(period="max", interval="1d", auto_adjust=True)
        points = _extract_closes(df)
    except Exception as exc:  # noqa: BLE001
        err = f"history: {exc}"
    if not points:
        try:
            df = yf.download(
                symbol, period="max", interval="1d",
                auto_adjust=True, progress=False, threads=False,
            )
            points = _extract_closes(df)
        except Exception as exc:  # noqa: BLE001
            err = f"{err + ' | ' if err else ''}download: {exc}"
    out: dict = {"symbol": symbol, "points": points}
    if not points and err:
        out["error"] = err
    return out


@app.get("/fundamentals")
def fundamentals(symbol: str, x_relay_token: str = Header(default="")) -> dict:
    """Revenue history + key fundamentals from yfinance."""
    _auth(x_relay_token)
    t = _ticker(symbol)
    info: dict = {}
    err = None
    try:
        info = t.get_info() or {}
    except Exception as exc:  # noqa: BLE001
        err = f"info: {exc}"

    revenue: list[dict] = []
    try:
        stmt = t.income_stmt
        if stmt is not None and "Total Revenue" in stmt.index:
            for date, val in stmt.loc["Total Revenue"].items():
                if val is not None and val == val:
                    revenue.append({"period": str(date)[:10], "revenue": float(val)})
            revenue.reverse()
    except Exception as exc:  # noqa: BLE001
        err = f"{err + ' | ' if err else ''}income_stmt: {exc}"

    out: dict = {
        "symbol": symbol,
        "name": info.get("longName") or info.get("shortName"),
        "exchange": info.get("fullExchangeName") or info.get("exchange"),
        "currency": info.get("currency"),
        "revenue": revenue,
        "fundamentals": {
            "market_cap": info.get("marketCap"),
            "pe": info.get("trailingPE"),
            "dividend_yield": _div_yield_pct(info),
            "week52_high": info.get("fiftyTwoWeekHigh"),
            "week52_low": info.get("fiftyTwoWeekLow"),
            "beta": info.get("beta"),
        },
        "short": {
            "shares_short": info.get("sharesShort"),
            "short_ratio": info.get("shortRatio"),  # days to cover
            "short_pct_float": info.get("shortPercentOfFloat"),
            "short_pct_outstanding": info.get("sharesPercentSharesOut"),
            "held_pct_inst": info.get("heldPercentInstitutions"),
            "held_pct_insiders": info.get("heldPercentInsiders"),
        },
        "dividends": _dividends_block(t, info),
        "earnings": _earnings_block(t),
    }
    if not info and not revenue and err:
        out["error"] = err
    return out

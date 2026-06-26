"""theWatcher yfinance relay — runs on a clean (home/residential) IP.

Yahoo blocks datacenter IPs (Railway), but serves residential ones, so this tiny
service runs the real yfinance library on a home box and theWatcher's Railway app
calls it. It's the free path to TSX price history + fundamentals.

Protect it with RELAY_TOKEN (sent as the X-Relay-Token header). Exposed to the
internet only via Tailscale Funnel, never a raw port-forward.
"""
from __future__ import annotations

import os
import traceback
from typing import Any

import yfinance as yf
from fastapi import FastAPI, Header, HTTPException, status

app = FastAPI(title="theWatcher yfinance relay", version="0.3.0")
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

    dy = info.get("dividendYield")
    out: dict = {
        "symbol": symbol,
        "name": info.get("longName") or info.get("shortName"),
        "exchange": info.get("fullExchangeName") or info.get("exchange"),
        "currency": info.get("currency"),
        "revenue": revenue,
        "fundamentals": {
            "market_cap": info.get("marketCap"),
            "pe": info.get("trailingPE"),
            "dividend_yield": (dy * 100 if isinstance(dy, (int, float)) and dy < 1 else dy),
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
    }
    if not info and not revenue and err:
        out["error"] = err
    return out

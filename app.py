"""theWatcher yfinance relay — runs on a clean (home/residential) IP.

Yahoo blocks datacenter IPs (Railway), but serves residential ones, so this tiny
service runs the real yfinance library on a home box and theWatcher's Railway app
calls it. It's the free path to TSX price history + fundamentals.

Protect it with RELAY_TOKEN (sent as the X-Relay-Token header). Exposed to the
internet only via Tailscale Funnel, never a raw port-forward.
"""
from __future__ import annotations

import os
from typing import Any

import yfinance as yf
from fastapi import FastAPI, Header, HTTPException, status

app = FastAPI(title="theWatcher yfinance relay", version="0.1.0")
TOKEN = os.environ.get("RELAY_TOKEN", "")


def _auth(token: str) -> None:
    if not TOKEN or token != TOKEN:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad or missing relay token")


def _ticker(symbol: str) -> Any:
    # curl_cffi (Chrome impersonation) helps yfinance even on clean IPs.
    try:
        from curl_cffi import requests as cffi

        return yf.Ticker(symbol, session=cffi.Session(impersonate="chrome"))
    except Exception:  # noqa: BLE001
        return yf.Ticker(symbol)


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/daily")
def daily(symbol: str, x_relay_token: str = Header(default="")) -> dict:
    """Full daily history: {symbol, points:[{date, close}]} (adjusted close)."""
    _auth(x_relay_token)
    try:
        df = _ticker(symbol).history(period="max", interval="1d", auto_adjust=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"yfinance error: {exc}") from exc
    points: list[dict] = []
    if df is not None and not df.empty and "Close" in df.columns:
        for idx, val in df["Close"].dropna().items():
            if val == val:  # not NaN
                date = idx.date().isoformat() if hasattr(idx, "date") else str(idx)[:10]
                points.append({"date": date, "close": round(float(val), 4)})
    return {"symbol": symbol, "points": points}


@app.get("/fundamentals")
def fundamentals(symbol: str, x_relay_token: str = Header(default="")) -> dict:
    """Revenue history + key fundamentals from yfinance."""
    _auth(x_relay_token)
    t = _ticker(symbol)
    info: dict = {}
    try:
        info = t.get_info() or {}
    except Exception:  # noqa: BLE001
        info = {}

    revenue: list[dict] = []
    try:
        stmt = t.income_stmt
        if stmt is not None and "Total Revenue" in stmt.index:
            for date, val in stmt.loc["Total Revenue"].items():
                if val is not None and val == val:
                    revenue.append({"period": str(date)[:10], "revenue": float(val)})
            revenue.reverse()
    except Exception:  # noqa: BLE001
        pass

    dy = info.get("dividendYield")
    return {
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
    }

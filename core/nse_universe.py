"""Official NSE Market Universe, Daily Bhavcopy & Sector Rotation Engine.

Uses zero-cost, official public NSE CSVs:
  - niftyindices.com constituent CSVs (Large/Mid/Small/Micro/Nifty 500 + 14 sectors)
  - nsearchives.nseindia.com daily sec_bhavdata_full CSV (~3,500+ NSE securities with
    Delivery %, Turnover in ₹ Lakhs, and No. of Trades)
  - Optional Yahoo Finance fetch for Market Mood (Nifty 50 + India VIX)

All data is persisted locally in SQLite for instant Stage-1 scanning across
500–2,000+ stocks without hitting Yahoo rate limits.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

from config import AppConfig, CONFIG, WatchlistItem
from core.indicators import atr, ema, rsi
from core.models import Candle
from core.price_action import (
    compute_cpr_and_pdhl,
    detect_fvgs,
    detect_liquidity_sweep,
    detect_rsi_divergence,
    detect_vcp_nr7,
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "text/csv,*/*",
}

NSE_INDICES: Dict[str, Dict[str, str]] = {
    # Broad & Market-Cap Tiers
    "NIFTY50": {"label": "Large Cap · Nifty 50", "group": "Cap", "file": "ind_nifty50list.csv"},
    "NEXT50": {"label": "Large Cap · Nifty Next 50", "group": "Cap", "file": "ind_niftynext50list.csv"},
    "MIDCAP150": {"label": "Mid Cap · Midcap 150", "group": "Cap", "file": "ind_niftymidcap150list.csv"},
    "SMALLCAP250": {"label": "Small Cap · Smallcap 250", "group": "Cap", "file": "ind_niftysmallcap250list.csv"},
    "MICROCAP250": {"label": "Micro Cap · Microcap 250", "group": "Cap", "file": "ind_niftymicrocap250_list.csv"},
    "NIFTY500": {"label": "Broad · Nifty 500", "group": "Cap", "file": "ind_nifty500list.csv"},
    # Sector Indices
    "BANK": {"label": "Sector · Bank", "group": "Sector", "file": "ind_niftybanklist.csv"},
    "IT": {"label": "Sector · IT", "group": "Sector", "file": "ind_niftyitlist.csv"},
    "PHARMA": {"label": "Sector · Pharma", "group": "Sector", "file": "ind_niftypharmalist.csv"},
    "AUTO": {"label": "Sector · Auto", "group": "Sector", "file": "ind_niftyautolist.csv"},
    "FMCG": {"label": "Sector · FMCG", "group": "Sector", "file": "ind_niftyfmcglist.csv"},
    "METAL": {"label": "Sector · Metal", "group": "Sector", "file": "ind_niftymetallist.csv"},
    "ENERGY": {"label": "Sector · Energy", "group": "Sector", "file": "ind_niftyenergylist.csv"},
    "REALTY": {"label": "Sector · Realty", "group": "Sector", "file": "ind_niftyrealtylist.csv"},
    "PSUBANK": {"label": "Sector · PSU Bank", "group": "Sector", "file": "ind_niftypsubanklist.csv"},
    "FIN": {"label": "Sector · Financial Services", "group": "Sector", "file": "ind_niftyfinancelist.csv"},
    "HEALTH": {"label": "Sector · Healthcare", "group": "Sector", "file": "ind_niftyhealthcarelist.csv"},
    "OILGAS": {"label": "Sector · Oil & Gas", "group": "Sector", "file": "ind_niftyoilgaslist.csv"},
    "MEDIA": {"label": "Sector · Media", "group": "Sector", "file": "ind_niftymedialist.csv"},
    "CONSDUR": {"label": "Sector · Consumer Durables", "group": "Sector", "file": "ind_niftyconsumerdurableslist.csv"},
}

SECTOR_KEYS = [k for k, v in NSE_INDICES.items() if v["group"] == "Sector"]


def _safe_float(val: str, default: float = 0.0) -> float:
    try:
        s = val.strip().replace(",", "")
        if not s or s == "-":
            return default
        return float(s)
    except Exception:
        return default


def _safe_int(val: str, default: int = 0) -> int:
    try:
        s = val.strip().replace(",", "")
        if not s or s == "-":
            return default
        return int(float(s))
    except Exception:
        return default


class NSEUniverseStore:
    def __init__(self, db_path: Path | None = None, config: AppConfig | None = None) -> None:
        self.config = config or CONFIG
        self.db_path = db_path or self.config.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._mood_cache: Tuple[float, Dict[str, Any]] | None = None

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS nse_constituents (
                    index_code TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    company_name TEXT NOT NULL DEFAULT '',
                    industry TEXT NOT NULL DEFAULT '',
                    isin TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (index_code, symbol)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS nse_bhavcopy (
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    prev_close REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    turnover_lacs REAL NOT NULL,
                    trades INTEGER NOT NULL,
                    deliv_qty INTEGER NOT NULL,
                    deliv_per REAL NOT NULL,
                    is_circuit INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (trade_date, symbol)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bhav_date ON nse_bhavcopy(trade_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bhav_sym ON nse_bhavcopy(symbol)")

    # ── Sync Official Index Lists ─────────────────────────────────────────────

    def _download_text(self, url: str, timeout: float = 8.0) -> str:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="ignore")

    def sync_indices(self, codes: Optional[List[str]] = None) -> Dict[str, Any]:
        target_codes = [c.upper() for c in (codes or list(NSE_INDICES.keys())) if c.upper() in NSE_INDICES]
        counts: Dict[str, int] = {}
        errors: Dict[str, str] = {}

        def _fetch(code: str) -> Tuple[str, List[Tuple[str, str, str, str, str]]]:
            url = f"https://niftyindices.com/IndexConstituent/{NSE_INDICES[code]['file']}"
            txt = self._download_text(url, timeout=8.0)
            rows: List[Tuple[str, str, str, str, str]] = []
            rd = csv.DictReader(io.StringIO(txt))
            for r in rd:
                sym = (r.get("Symbol") or "").strip().upper()
                if not sym:
                    continue
                rows.append((
                    code,
                    sym,
                    (r.get("Company Name") or "").strip(),
                    (r.get("Industry") or "").strip(),
                    (r.get("ISIN Code") or "").strip(),
                ))
            return code, rows

        fetched: List[Tuple[str, List[Tuple[str, str, str, str, str]]]] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(_fetch, c): c for c in target_codes}
            for fut in as_completed(futs):
                code = futs[fut]
                try:
                    c, rows = fut.result()
                    if rows:
                        fetched.append((c, rows))
                        counts[c] = len(rows)
                    else:
                        errors[code] = "Empty CSV"
                except Exception as exc:
                    errors[code] = str(exc)

        if fetched:
            with self._conn() as conn:
                for code, rows in fetched:
                    conn.execute("DELETE FROM nse_constituents WHERE index_code = ?", (code,))
                    conn.executemany(
                        "INSERT OR REPLACE INTO nse_constituents (index_code, symbol, company_name, industry, isin) VALUES (?, ?, ?, ?, ?)",
                        rows,
                    )

        return {"ok": len(counts) > 0, "synced": len(counts), "counts": counts, "errors": errors}

    # ── Sync NSE Daily Bhavcopy (Full Market + Delivery %) ────────────────────

    def _existing_bhav_dates(self) -> set[str]:
        with self._conn() as conn:
            rows = conn.execute("SELECT DISTINCT trade_date FROM nse_bhavcopy").fetchall()
        return {r["trade_date"] for r in rows}

    def sync_bhavcopy(self, days_back: int = 12, force_latest: bool = False) -> Dict[str, Any]:
        existing = self._existing_bhav_dates()
        candidate_dates: List[datetime] = []
        cur = datetime.now()
        while len(candidate_dates) < days_back:
            if cur.weekday() < 5:
                candidate_dates.append(cur)
            cur -= timedelta(days=1)

        to_fetch: List[datetime] = []
        for idx, dt in enumerate(candidate_dates):
            iso = dt.strftime("%Y-%m-%d")
            if iso not in existing or (force_latest and idx == 0):
                to_fetch.append(dt)

        def _fetch_day(dt: datetime) -> Tuple[str, List[Tuple[Any, ...]]]:
            stamp = dt.strftime("%d%m%Y")
            iso = dt.strftime("%Y-%m-%d")
            url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{stamp}.csv"
            txt = self._download_text(url, timeout=9.0)
            rd = csv.reader(io.StringIO(txt))
            header = [h.strip().upper() for h in next(rd, [])]
            if "SYMBOL" not in header or "SERIES" not in header:
                return iso, []
            col = {name: i for i, name in enumerate(header)}
            batch: List[Tuple[Any, ...]] = []
            for r in rd:
                if len(r) < 15:
                    continue
                if r[col["SERIES"]].strip().upper() != "EQ":
                    continue
                sym = r[col["SYMBOL"]].strip().upper()
                o = _safe_float(r[col["OPEN_PRICE"]])
                h = _safe_float(r[col["HIGH_PRICE"]])
                lo = _safe_float(r[col["LOW_PRICE"]])
                c = _safe_float(r[col["CLOSE_PRICE"]])
                pc = _safe_float(r[col["PREV_CLOSE"]], c)
                vol = _safe_int(r[col["TTL_TRD_QNTY"]])
                to_lacs = _safe_float(r[col["TURNOVER_LACS"]])
                trades = _safe_int(r[col["NO_OF_TRADES"]])
                dq = _safe_int(r[col["DELIV_QTY"]])
                dp = _safe_float(r[col["DELIV_PER"]])
                if c <= 0 or vol < 0:
                    continue
                is_circ = 1 if (abs(h - lo) <= max(0.01, c * 0.0005)) else 0
                batch.append((iso, sym, o, h, lo, c, pc, vol, to_lacs, trades, dq, dp, is_circ))
            return iso, batch

        saved_dates: List[str] = []
        skipped: List[str] = []
        total_rows = 0

        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(_fetch_day, dt): dt.strftime("%Y-%m-%d") for dt in to_fetch}
            results: List[Tuple[str, List[Tuple[Any, ...]]]] = []
            for fut in as_completed(futs):
                iso = futs[fut]
                try:
                    d_iso, rows = fut.result()
                    if rows:
                        results.append((d_iso, rows))
                    else:
                        skipped.append(iso)
                except Exception:
                    skipped.append(iso)

        if results:
            with self._conn() as conn:
                for d_iso, rows in results:
                    conn.execute("DELETE FROM nse_bhavcopy WHERE trade_date = ?", (d_iso,))
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO nse_bhavcopy
                            (trade_date, symbol, open, high, low, close, prev_close, volume, turnover_lacs, trades, deliv_qty, deliv_per, is_circuit)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                    saved_dates.append(d_iso)
                    total_rows += len(rows)

        return {
            "ok": True,
            "new_dates": sorted(saved_dates, reverse=True),
            "skipped_dates": sorted(skipped, reverse=True),
            "rows_inserted": total_rows,
            "all_dates": sorted(self._existing_bhav_dates(), reverse=True),
        }

    # ── Status & Metadata ─────────────────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        with self._conn() as conn:
            idx_rows = conn.execute(
                "SELECT index_code, COUNT(*) AS cnt FROM nse_constituents GROUP BY index_code"
            ).fetchall()
            dates = [r["trade_date"] for r in conn.execute("SELECT DISTINCT trade_date FROM nse_bhavcopy ORDER BY trade_date DESC").fetchall()]
            latest_cnt = 0
            if dates:
                latest_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM nse_bhavcopy WHERE trade_date = ?", (dates[0],)).fetchone()["cnt"]
        counts = {r["index_code"]: r["cnt"] for r in idx_rows}
        return {
            "indices": [
                {
                    "code": code,
                    "label": meta["label"],
                    "group": meta["group"],
                    "count": counts.get(code, 0),
                }
                for code, meta in NSE_INDICES.items()
            ],
            "total_indices_synced": len(counts),
            "bhavcopy_dates": dates,
            "latest_bhav_date": dates[0] if dates else None,
            "latest_bhav_count": int(latest_cnt),
        }

    def get_delivery_map(self, trade_date: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
        """Return latest Delivery %, Turnover (Cr), and circuit flag keyed by symbol."""
        with self._conn() as conn:
            if not trade_date:
                row = conn.execute("SELECT MAX(trade_date) AS d FROM nse_bhavcopy").fetchone()
                trade_date = row["d"] if row else None
            if not trade_date:
                return {}
            rows = conn.execute(
                "SELECT symbol, close, prev_close, volume, turnover_lacs, deliv_qty, deliv_per, is_circuit FROM nse_bhavcopy WHERE trade_date = ?",
                (trade_date,),
            ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            chg = ((r["close"] - r["prev_close"]) / r["prev_close"] * 100.0) if r["prev_close"] > 0 else 0.0
            out[r["symbol"]] = {
                "trade_date": trade_date,
                "deliv_per": round(float(r["deliv_per"]), 2),
                "deliv_qty": int(r["deliv_qty"]),
                "turnover_cr": round(float(r["turnover_lacs"]) / 100.0, 2),
                "is_circuit": bool(r["is_circuit"]),
                "eod_change_pct": round(chg, 2),
            }
        return out

    def get_index_symbols(self, index_code: str) -> List[WatchlistItem]:
        code = index_code.upper()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT symbol, company_name, industry FROM nse_constituents WHERE index_code = ? ORDER BY symbol",
                (code,),
            ).fetchall()
        dmap = self.get_delivery_map()
        items: List[WatchlistItem] = []
        for r in rows:
            sym = r["symbol"]
            items.append(
                WatchlistItem(
                    symbol=sym,
                    exchange="NSE",
                    segment="CASH",
                    sector=r["industry"] or code,
                    lot_size=1,
                    base_price=1000.0,
                    yahoo_symbol=f"{sym}.NS",
                    volatility=0.018,
                )
            )
        return items

    # ── Cap-Tier Lookup ───────────────────────────────────────────────────────

    def _cap_tier_map(self) -> Dict[str, str]:
        tier_order = [
            ("MICROCAP250", "Micro"),
            ("SMALLCAP250", "Small"),
            ("MIDCAP150", "Mid"),
            ("NEXT50", "Large"),
            ("NIFTY50", "Large"),
        ]
        m: Dict[str, str] = {}
        with self._conn() as conn:
            for code, label in tier_order:
                for r in conn.execute("SELECT symbol FROM nse_constituents WHERE index_code = ?", (code,)).fetchall():
                    m[r["symbol"]] = label
        return m

    # ── Market Mood (Nifty 50 + India VIX) ────────────────────────────────────

    def get_market_mood(self, force: bool = False) -> Dict[str, Any]:
        now = datetime.now().timestamp()
        if not force and self._mood_cache and (now - self._mood_cache[0]) < 20.0:
            return self._mood_cache[1]

        def _q(sym: str) -> Tuple[Optional[float], Optional[float], Optional[float]]:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=3mo"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            res = data["chart"]["result"][0]
            meta = res["meta"]
            closes = [c for c in res["indicators"]["quote"][0].get("close", []) if c is not None]
            px = float(meta.get("regularMarketPrice") or (closes[-1] if closes else 0))
            prev = float(meta.get("previousClose") or meta.get("chartPreviousClose") or (closes[-2] if len(closes) >= 2 else px))
            if len(closes) >= 2:
                prev = float(closes[-2])
            # Yahoo daily bars occasionally have a null bar for yesterday; cross-check 1h bars for exact prior IST day's close
            try:
                u1h = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1h&range=5d"
                with urllib.request.urlopen(urllib.request.Request(u1h, headers={"User-Agent": "Mozilla/5.0"}), timeout=4.0) as r1h:
                    d1h = json.loads(r1h.read().decode("utf-8"))["chart"]["result"][0]
                ts1h = d1h.get("timestamp", [])
                cl1h = d1h["indicators"]["quote"][0].get("close", [])
                if ts1h and cl1h:
                    latest_day = datetime.utcfromtimestamp(ts1h[-1] + 19800).strftime("%Y-%m-%d")
                    prior_closes = [
                        float(cl1h[i]) for i in range(len(ts1h))
                        if i < len(cl1h) and cl1h[i] is not None
                        and datetime.utcfromtimestamp(ts1h[i] + 19800).strftime("%Y-%m-%d") < latest_day
                    ]
                    if prior_closes:
                        prev = prior_closes[-1]
            except Exception:
                pass
            chg = ((px - prev) / prev * 100.0) if prev > 0 else 0.0
            ema20 = sum(closes[-20:]) / min(20, len(closes)) if closes else px
            return round(px, 2), round(chg, 2), round(ema20, 2)

        nifty_px = nifty_chg = nifty_sma20 = None
        vix_px = vix_chg = None
        try:
            nifty_px, nifty_chg, nifty_sma20 = _q("^NSEI")
        except Exception:
            pass
        try:
            vix_px, vix_chg, _ = _q("^INDIAVIX")
        except Exception:
            pass

        mood = "NEUTRAL"
        note = "Mixed market — be selective with entries."
        if nifty_px is not None:
            above_20 = nifty_sma20 is not None and nifty_px >= nifty_sma20
            high_vix = vix_px is not None and vix_px >= 20.0
            if high_vix or (not above_20 and (nifty_chg or 0) <= -0.7):
                mood = "CAUTION"
                note = "Weak Nifty or elevated VIX — protect capital, smaller sizes."
            elif above_20 and (nifty_chg or 0) >= 0.0:
                mood = "RISK-ON"
                note = "Nifty above 20-day avg with contained VIX — favorable for breakouts."

        payload = {
            "mood": mood,
            "note": note,
            "nifty": nifty_px,
            "nifty_change_pct": nifty_chg,
            "nifty_20avg": nifty_sma20,
            "vix": vix_px,
            "vix_change_pct": vix_chg,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
        }
        self._mood_cache = (now, payload)
        return payload

    # ── Sector Rotation Heatmap ───────────────────────────────────────────────

    def get_sector_heatmap(self) -> Dict[str, Any]:
        with self._conn() as conn:
            dates = [r["trade_date"] for r in conn.execute("SELECT DISTINCT trade_date FROM nse_bhavcopy ORDER BY trade_date DESC LIMIT 2").fetchall()]
            if not dates:
                return {"trade_date": None, "sectors": []}
            latest_d = dates[0]
            bhav = {
                r["symbol"]: dict(r)
                for r in conn.execute("SELECT symbol, close, prev_close, deliv_per, turnover_lacs FROM nse_bhavcopy WHERE trade_date = ?", (latest_d,)).fetchall()
            }
            sectors: List[Dict[str, Any]] = []
            for code in SECTOR_KEYS:
                syms = [r["symbol"] for r in conn.execute("SELECT symbol FROM nse_constituents WHERE index_code = ?", (code,)).fetchall()]
                matched = []
                for s in syms:
                    b = bhav.get(s)
                    if b and b["prev_close"] > 0:
                        chg = (b["close"] - b["prev_close"]) / b["prev_close"] * 100.0
                        matched.append((s, chg, b["deliv_per"]))
                if not matched:
                    continue
                avg_chg = sum(m[1] for m in matched) / len(matched)
                avg_deliv = sum(m[2] for m in matched) / len(matched)
                adv = sum(1 for m in matched if m[1] > 0)
                top = max(matched, key=lambda x: x[1])
                sectors.append({
                    "code": code,
                    "label": NSE_INDICES[code]["label"].replace("Sector · ", ""),
                    "count": len(matched),
                    "avg_change_pct": round(avg_chg, 2),
                    "adv_pct": round(adv / len(matched) * 100.0, 0),
                    "avg_deliv_per": round(avg_deliv, 1),
                    "top_symbol": top[0],
                    "top_change_pct": round(top[1], 2),
                })
        sectors.sort(key=lambda x: x["avg_change_pct"], reverse=True)
        return {"trade_date": latest_d, "sectors": sectors}

    # ── Stage-1 Full-Market Scanner (500–3,500+ NSE stocks in ~1 second!) ─────

    def scan_universe(
        self,
        universe: str = "NIFTY500",
        min_turnover_cr: float = 5.0,
        min_price: float = 20.0,
        max_price: float = 0.0,
        min_deliv_per: float = 0.0,
        exclude_circuit: bool = True,
        setup_filter: str = "ALL",  # ALL | ACCUMULATION | VOLUME_BURST | NEAR_HIGH | OVERSOLD_DIP | GAP_UP | DISTRIBUTION
        search: str = "",
        sort_by: str = "score",  # score | change_pct | deliv_per | turnover_cr | vol_burst
        limit: int = 120,
    ) -> Dict[str, Any]:
        u_code = universe.upper()
        with self._conn() as conn:
            dates = [
                r["trade_date"]
                for r in conn.execute("SELECT DISTINCT trade_date FROM nse_bhavcopy ORDER BY trade_date DESC LIMIT 20").fetchall()
            ]
            if not dates:
                return {
                    "needs_sync": True,
                    "message": "Click 'Sync NSE Market Data' once to download official NSE lists & daily Bhavcopy.",
                    "results": [],
                    "total_scanned": 0,
                }
            latest_d = dates[0]

            # Allowed symbols by selected universe
            allowed: Optional[Dict[str, Dict[str, str]]] = None
            if u_code != "ALL_NSE":
                rows_c = conn.execute(
                    "SELECT symbol, company_name, industry FROM nse_constituents WHERE index_code = ?",
                    (u_code,),
                ).fetchall()
                allowed = {r["symbol"]: {"company": r["company_name"], "industry": r["industry"]} for r in rows_c}

            cap_map = self._cap_tier_map()
            company_map: Dict[str, Dict[str, str]] = {}
            for r in conn.execute("SELECT symbol, company_name, industry FROM nse_constituents").fetchall():
                if r["symbol"] not in company_map:
                    company_map[r["symbol"]] = {"company": r["company_name"], "industry": r["industry"]}

            # Load recent history for volume burst, multi-day return, high/low, deliv avg
            hist_rows = conn.execute(
                """
                SELECT trade_date, symbol, open, high, low, close, prev_close, volume, turnover_lacs, trades, deliv_qty, deliv_per, is_circuit
                FROM nse_bhavcopy
                WHERE trade_date >= ?
                ORDER BY symbol, trade_date ASC
                """,
                (dates[-1],),
            ).fetchall()

        by_sym: Dict[str, List[Dict[str, Any]]] = {}
        for r in hist_rows:
            sym = r["symbol"]
            if allowed is not None and sym not in allowed:
                continue
            by_sym.setdefault(sym, []).append(dict(r))

        search_q = search.strip().upper()
        results: List[Dict[str, Any]] = []
        total_seen = 0

        for sym, series in by_sym.items():
            last = series[-1]
            if last["trade_date"] != latest_d:
                continue
            total_seen += 1

            close = float(last["close"])
            prev_c = float(last["prev_close"]) or close
            open_p = float(last["open"])
            high_p = float(last["high"])
            low_p = float(last["low"])
            vol = int(last["volume"])
            turnover_cr = float(last["turnover_lacs"]) / 100.0
            deliv_per = float(last["deliv_per"])
            is_circ = bool(last["is_circuit"])

            if exclude_circuit and is_circ:
                continue
            if turnover_cr < min_turnover_cr:
                continue
            if close < min_price:
                continue
            if max_price > 0 and close > max_price:
                continue
            if deliv_per < min_deliv_per:
                continue

            meta = (allowed.get(sym) if allowed else None) or company_map.get(sym) or {"company": sym, "industry": "NSE Equity"}
            if search_q and search_q not in sym and search_q not in meta["company"].upper() and search_q not in meta["industry"].upper():
                continue

            chg_pct = ((close - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0
            gap_pct = ((open_p - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0

            prior = series[:-1]
            avg_vol = (sum(x["volume"] for x in prior) / len(prior)) if prior else float(max(vol, 1))
            avg_deliv = (sum(x["deliv_per"] for x in prior) / len(prior)) if prior else deliv_per
            vol_burst = (vol / avg_vol) if avg_vol > 0 else 1.0
            deliv_diff = deliv_per - avg_deliv
            ret_5d = ((close - series[-min(len(series), 6)]["close"]) / max(series[-min(len(series), 6)]["close"], 1e-6) * 100.0) if len(series) >= 3 else chg_pct
            recent_high = max(x["high"] for x in series)
            dist_high_pct = ((close - recent_high) / recent_high * 100.0) if recent_high > 0 else 0.0

            # Classify setup tags
            tags: List[str] = []
            is_accum = chg_pct >= 0.4 and deliv_per >= 48.0 and (deliv_diff >= 4.0 or vol_burst >= 1.25)
            is_dist = chg_pct <= -0.8 and deliv_per >= 48.0 and vol_burst >= 1.25
            is_vburst = vol_burst >= 1.8
            is_near_hi = dist_high_pct >= -1.8 and chg_pct >= 0
            is_gap_up = gap_pct >= 1.5 and close >= open_p * 0.995
            is_dip = ret_5d <= -4.0 and close >= open_p

            if is_accum:
                tags.append("ACCUMULATION")
            if is_vburst:
                tags.append("VOL BURST")
            if is_near_hi:
                tags.append("NEAR HIGH")
            if is_gap_up:
                tags.append("GAP UP")
            if is_dip:
                tags.append("OVERSOLD DIP")
            if is_dist:
                tags.append("DISTRIBUTION")

            sf = setup_filter.upper()
            if sf == "ACCUMULATION" and not is_accum:
                continue
            if sf == "VOLUME_BURST" and not is_vburst:
                continue
            if sf == "NEAR_HIGH" and not is_near_hi:
                continue
            if sf == "GAP_UP" and not is_gap_up:
                continue
            if sf == "OVERSOLD_DIP" and not is_dip:
                continue
            if sf == "DISTRIBUTION" and not is_dist:
                continue

            # Quantitative Stage-1 Opportunity Score (0–100)
            score = 50.0
            score += max(-15.0, min(18.0, chg_pct * 3.0))
            score += max(-10.0, min(14.0, (vol_burst - 1.0) * 8.0))
            if chg_pct >= 0:
                score += max(-6.0, min(14.0, (deliv_per - 40.0) * 0.45))
                if deliv_diff >= 5.0:
                    score += 5.0
            else:
                score -= max(0.0, min(10.0, (deliv_per - 45.0) * 0.3))
            if is_near_hi:
                score += 6.0
            if is_accum:
                score += 6.0
            score = max(0.0, min(100.0, round(score, 1)))

            results.append({
                "symbol": sym,
                "exchange": "NSE",
                "segment": "CASH",
                "company": meta["company"],
                "sector": meta["industry"] or "Equity",
                "cap_tier": cap_map.get(sym, "Other"),
                "close": round(close, 2),
                "change_pct": round(chg_pct, 2),
                "ret_5d_pct": round(ret_5d, 2),
                "gap_pct": round(gap_pct, 2),
                "turnover_cr": round(turnover_cr, 2),
                "volume": vol,
                "vol_burst": round(vol_burst, 2),
                "deliv_per": round(deliv_per, 2),
                "deliv_diff": round(deliv_diff, 1),
                "dist_high_pct": round(dist_high_pct, 2),
                "is_circuit": is_circ,
                "tags": tags[:3],
                "score": score,
                "trade_date": latest_d,
            })

        sort_map = {
            "score": lambda x: x["score"],
            "change_pct": lambda x: x["change_pct"],
            "deliv_per": lambda x: x["deliv_per"],
            "turnover_cr": lambda x: x["turnover_cr"],
            "vol_burst": lambda x: x["vol_burst"],
        }
        results.sort(key=sort_map.get(sort_by, sort_map["score"]), reverse=True)

        return {
            "needs_sync": False,
            "universe": u_code,
            "trade_date": latest_d,
            "history_days": len(dates),
            "total_scanned": total_seen,
            "matched": len(results),
            "results": results[:limit],
        }

    # ── Full-Market Local EOD Ratings (ALL 2,821 NSE stocks, ZERO Yahoo limits!) ──

    def rate_all_from_bhavcopy(
        self,
        universe: str = "NIFTY500",
        rating_filter: str = "ALL",
        confirmed_only: bool = False,
        min_turnover_cr: float = 5.0,
        min_price: float = 20.0,
        max_price: float = 0.0,
        min_deliv_per: float = 0.0,
        exclude_circuit: bool = True,
        search: str = "",
        limit: int = 150,
    ) -> Dict[str, Any]:
        """Compute BUY/HOLD/SELL + non-lagging checks across ALL cached NSE stocks locally."""
        u_code = universe.upper()
        with self._conn() as conn:
            dates = [
                r["trade_date"]
                for r in conn.execute("SELECT DISTINCT trade_date FROM nse_bhavcopy ORDER BY trade_date DESC LIMIT 80").fetchall()
            ]
            if not dates:
                return {"needs_sync": True, "message": "Click 'Sync 65D History' first.", "results": [], "summary": {}}
            latest_d = dates[0]
            oldest_d = dates[-1]

            allowed: Optional[Dict[str, Dict[str, str]]] = None
            if u_code != "ALL_NSE":
                rows_c = conn.execute(
                    "SELECT symbol, company_name, industry FROM nse_constituents WHERE index_code = ?",
                    (u_code,),
                ).fetchall()
                allowed = {r["symbol"]: {"company": r["company_name"], "industry": r["industry"]} for r in rows_c}

            cap_map = self._cap_tier_map()
            company_map: Dict[str, Dict[str, str]] = {}
            for r in conn.execute("SELECT symbol, company_name, industry FROM nse_constituents").fetchall():
                if r["symbol"] not in company_map:
                    company_map[r["symbol"]] = {"company": r["company_name"], "industry": r["industry"]}

            hist_rows = conn.execute(
                """
                SELECT trade_date, symbol, open, high, low, close, prev_close, volume, turnover_lacs, deliv_per, is_circuit
                FROM nse_bhavcopy
                WHERE trade_date >= ?
                ORDER BY symbol, trade_date ASC
                """,
                (oldest_d,),
            ).fetchall()

        by_sym: Dict[str, List[Dict[str, Any]]] = {}
        for r in hist_rows:
            sym = r["symbol"]
            if allowed is not None and sym not in allowed:
                continue
            by_sym.setdefault(sym, []).append(dict(r))

        search_q = search.strip().upper()
        all_rated: List[Dict[str, Any]] = []
        counts = {"STRONG BUY": 0, "BUY": 0, "HOLD / WAIT": 0, "SELL": 0, "STRONG SELL": 0, "CONFIRMED": 0, "CONFLICT": 0}
        has_deep_hist = len(dates) >= 35

        for sym, series in by_sym.items():
            last = series[-1]
            if last["trade_date"] != latest_d or len(series) < 10:
                continue

            close = float(last["close"])
            prev_c = float(last["prev_close"]) or close
            turnover_cr = float(last["turnover_lacs"]) / 100.0
            deliv_per = float(last["deliv_per"])
            is_circ = bool(last["is_circuit"])

            if exclude_circuit and is_circ:
                continue
            if turnover_cr < min_turnover_cr:
                continue
            if close < min_price:
                continue
            if max_price > 0 and close > max_price:
                continue
            if deliv_per < min_deliv_per:
                continue

            meta = (allowed.get(sym) if allowed else None) or company_map.get(sym) or {"company": sym, "industry": "NSE Equity"}
            if search_q and search_q not in sym and search_q not in meta["company"].upper() and search_q not in meta["industry"].upper():
                continue

            candles = [
                Candle(
                    timestamp=x["trade_date"],
                    open=float(x["open"]),
                    high=float(x["high"]),
                    low=float(x["low"]),
                    close=float(x["close"]),
                    volume=float(x["volume"]),
                )
                for x in series
            ]
            closes = [c.close for c in candles]
            highs = [c.high for c in candles]
            lows = [c.low for c in candles]
            chg_pct = ((close - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0
            ret_5d = ((close - closes[-min(len(closes), 6)]) / max(closes[-min(len(closes), 6)], 1e-6) * 100.0)

            prior_vols = [c.volume for c in candles[:-1]]
            avg_vol = (sum(prior_vols[-20:]) / min(20, len(prior_vols))) if prior_vols else max(candles[-1].volume, 1.0)
            vol_burst = (candles[-1].volume / avg_vol) if avg_vol > 0 else 1.0
            prior_deliv = [float(x["deliv_per"]) for x in series[:-1]]
            avg_deliv = (sum(prior_deliv[-20:]) / min(20, len(prior_deliv))) if prior_deliv else deliv_per
            deliv_diff = deliv_per - avg_deliv
            recent_hi = max(highs[-min(len(highs), 20):])
            dist_high_pct = ((close - recent_hi) / recent_hi * 100.0) if recent_hi > 0 else 0.0

            score = 50.0
            bull_c = 0
            bear_c = 0
            tags: List[str] = []

            ema9_s = ema(closes, 9)
            ema20_s = ema(closes, min(20, len(closes) - 1))
            if ema9_s[-1] and ema20_s[-1]:
                if close > ema20_s[-1] and ema9_s[-1] >= ema20_s[-1]:
                    score += 10
                    bull_c += 1
                elif close < ema20_s[-1] and ema9_s[-1] <= ema20_s[-1]:
                    score -= 10
                    bear_c += 1

            rsi_s = rsi(closes, 14) if len(closes) > 15 else [None] * len(closes)
            rsi_v = rsi_s[-1]
            if rsi_v is not None:
                if 50 <= rsi_v <= 68:
                    score += 6
                elif 30 <= rsi_v < 48:
                    score -= 6
                elif rsi_v >= 76:
                    score -= 4

            if len(candles) >= 28:
                div = detect_rsi_divergence(candles, rsi_s, lookback_bars=min(55, len(candles) - 1), max_age_bars=10)
                if div["signal"] == "BULLISH":
                    bull_c += 1
                    score += 10
                    tags.append("BULL DIV")
                elif div["signal"] == "BEARISH":
                    bear_c += 1
                    score -= 10
                    tags.append("BEAR DIV")

                vcp = detect_vcp_nr7(candles)
                if vcp["breakout_dir"] == "UP":
                    bull_c += 1
                    score += 8
                    tags.append("VCP BREAK↑")
                elif vcp["breakout_dir"] == "DOWN":
                    bear_c += 1
                    score -= 8
                    tags.append("VCP BREAK↓")
                elif vcp["state"] in ("VCP_NR7_READY", "VCP_TIGHT", "NR7"):
                    tags.append("NR7/VCP")

                sw = detect_liquidity_sweep(candles, lookback=15)
                if sw["signal"] == "BULLISH":
                    bull_c += 1
                    score += 7
                    tags.append("SWEEP LOW")
                elif sw["signal"] == "BEARISH":
                    bear_c += 1
                    score -= 7
                    tags.append("SWEEP HIGH")

                fvg = detect_fvgs(candles, max_zones=4, lookback=min(50, len(candles) - 2))
                if fvg["retest"] == "BULLISH_RETEST":
                    bull_c += 1
                    score += 7
                    tags.append("BULL FVG")
                elif fvg["retest"] == "BEARISH_RETEST":
                    bear_c += 1
                    score -= 7
                    tags.append("BEAR FVG")

            cpr = compute_cpr_and_pdhl(candles)
            if cpr["position"] == "ABOVE_TC":
                bull_c += 1
                score += 5
            elif cpr["position"] == "BELOW_BC":
                bear_c += 1
                score -= 5

            if deliv_per >= 52.0 and chg_pct >= 0.3 and (deliv_diff >= 3.0 or vol_burst >= 1.2):
                bull_c += 1
                score += 8
                tags.append(f"DELIV {deliv_per:.0f}%↑")
            elif deliv_per >= 52.0 and chg_pct <= -0.6 and vol_burst >= 1.2:
                bear_c += 1
                score -= 8
                tags.append(f"DELIV {deliv_per:.0f}%↓")

            if vol_burst >= 1.8:
                tags.append("VOL BURST")

            final_score = max(0, min(100, int(round(score))))
            if bull_c >= 2 and bear_c >= 2:
                confirmation = "CONFLICT"
            elif max(bull_c, bear_c) >= 3 and min(bull_c, bear_c) <= 1:
                confirmation = "CONFIRMED"
            elif max(bull_c, bear_c) >= 2:
                confirmation = "PARTIAL"
            else:
                confirmation = "LOW"

            if confirmation == "PARTIAL":
                final_score = min(final_score, 78) if final_score >= 50 else max(final_score, 22)
            elif confirmation in ("LOW", "CONFLICT"):
                final_score = min(final_score, 64) if final_score >= 50 else max(final_score, 36)

            if final_score >= 70 and confirmation == "CONFIRMED" and bull_c > bear_c:
                rating = "STRONG BUY"
            elif final_score >= 60 and bull_c >= bear_c and confirmation != "CONFLICT":
                rating = "BUY"
            elif final_score <= 30 and confirmation == "CONFIRMED" and bear_c > bull_c:
                rating = "STRONG SELL"
            elif final_score <= 40 and bear_c >= bull_c and confirmation != "CONFLICT":
                rating = "SELL"
            else:
                rating = "HOLD / WAIT"

            counts[rating] += 1
            if confirmation == "CONFIRMED":
                counts["CONFIRMED"] += 1
            if confirmation == "CONFLICT":
                counts["CONFLICT"] += 1

            atr_s = atr(highs, lows, closes, 14) if len(closes) >= 15 else [None]
            atr_v = atr_s[-1] or (close * 0.02)
            sl_dist = max(close * 0.005, min(close * 0.08, atr_v * 1.8))
            is_buy = rating in ("STRONG BUY", "BUY") or (rating == "HOLD / WAIT" and final_score >= 50)
            sl_px = round(close - sl_dist if is_buy else close + sl_dist, 2)
            tgt_px = round(close + sl_dist * 2.0 if is_buy else max(0.05, close - sl_dist * 2.0), 2)

            if rating_filter != "ALL" and rating != rating_filter.upper():
                continue
            if confirmed_only and confirmation != "CONFIRMED":
                continue

            all_rated.append({
                "symbol": sym,
                "exchange": "NSE",
                "segment": "CASH",
                "company": meta["company"],
                "sector": meta["industry"] or "Equity",
                "cap_tier": cap_map.get(sym, "Other"),
                "close": round(close, 2),
                "change_pct": round(chg_pct, 2),
                "ret_5d_pct": round(ret_5d, 2),
                "turnover_cr": round(turnover_cr, 2),
                "vol_burst": round(vol_burst, 2),
                "deliv_per": round(deliv_per, 2),
                "deliv_diff": round(deliv_diff, 1),
                "dist_high_pct": round(dist_high_pct, 2),
                "rsi_14": round(rsi_v, 1) if rsi_v is not None else None,
                "rating": rating,
                "confirmation": confirmation,
                "bull_checks": bull_c,
                "bear_checks": bear_c,
                "stop_loss": sl_px,
                "target": tgt_px,
                "tags": tags[:4],
                "has_bull_div": "BULL DIV" in tags,
                "score": final_score,
                "trade_date": latest_d,
            })

        rating_rank = {"STRONG BUY": 0, "BUY": 1, "HOLD / WAIT": 2, "SELL": 3, "STRONG SELL": 4}
        conf_rank = {"CONFIRMED": 0, "PARTIAL": 1, "LOW": 2, "CONFLICT": 3}
        all_rated.sort(key=lambda x: (rating_rank.get(x["rating"], 2), conf_rank.get(x["confirmation"], 2), -x["score"]))

        return {
            "needs_sync": False,
            "mode": "EOD_LOCAL_RATINGS",
            "universe": u_code,
            "trade_date": latest_d,
            "history_days": len(dates),
            "has_deep_history": has_deep_hist,
            "summary": {
                "total": sum(counts[k] for k in ("STRONG BUY", "BUY", "HOLD / WAIT", "SELL", "STRONG SELL")),
                "strong_buy": counts["STRONG BUY"],
                "buy": counts["BUY"],
                "hold": counts["HOLD / WAIT"],
                "sell": counts["SELL"],
                "strong_sell": counts["STRONG SELL"],
                "confirmed": counts["CONFIRMED"],
                "conflicts": counts["CONFLICT"],
            },
            "matched": len(all_rated),
            "results": all_rated[:limit],
        }

"""Load and validate 1-minute OHLCV bars for backtesting.

Expected input: one file per symbol (``SYMBOL.csv``, ``SYMBOL.csv.gz`` or
``SYMBOL.xlsx``) with columns timestamp, open, high, low, close, volume.
Timestamps are exchange-local (IST) bar start times. Market data is not
committed to the repository; point the loader at a local folder.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from pathlib import Path

import numpy as np
import pandas as pd

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 29)
REQUIRED = ["timestamp", "open", "high", "low", "close", "volume"]


@dataclass
class DataReport:
    symbol: str
    rows: int
    first: pd.Timestamp | None
    last: pd.Timestamp | None
    days: int
    dropped_bad_rows: int


def _read(path: Path) -> pd.DataFrame:
    name = path.name.lower()
    if name.endswith(".xlsx"):
        return pd.read_excel(path)
    if name.endswith(".csv") or name.endswith(".csv.gz"):
        return pd.read_csv(path)
    raise ValueError(f"Unsupported file type: {path}")


def symbol_from_path(path: Path) -> str:
    name = path.name
    for suffix in (".csv.gz", ".csv", ".xlsx"):
        if name.lower().endswith(suffix):
            return name[: -len(suffix)].upper()
    return path.stem.upper()


def clean_bars(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Normalise columns, drop malformed rows and keep regular-session bars only."""
    df = df.rename(columns={c: c.strip().lower() for c in df.columns})
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"Missing columns: {missing}")
    df = df[REQUIRED].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"].astype(str), errors="coerce")
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    before = len(df)
    df = df.dropna()
    ok = ((df["low"] <= df[["open", "close"]].min(axis=1))
          & (df["high"] >= df[["open", "close"]].max(axis=1))
          & (df["low"] > 0) & (df["volume"] >= 0))
    df = df[ok]
    t = df["timestamp"].dt.time
    df = df[(t >= SESSION_OPEN) & (t <= SESSION_CLOSE)]
    df = df.sort_values("timestamp").drop_duplicates("timestamp", keep="last")
    dropped = before - len(df)
    df = df.reset_index(drop=True)
    df["date"] = df["timestamp"].dt.normalize()
    df["minute"] = (df["timestamp"].dt.hour * 60 + df["timestamp"].dt.minute
                    - (SESSION_OPEN.hour * 60 + SESSION_OPEN.minute)).astype(np.int32)
    return df, dropped


def load_symbol(path: Path) -> tuple[pd.DataFrame, DataReport]:
    raw = _read(path)
    df, dropped = clean_bars(raw)
    sym = symbol_from_path(path)
    rep = DataReport(sym, len(df),
                     df["timestamp"].iloc[0] if len(df) else None,
                     df["timestamp"].iloc[-1] if len(df) else None,
                     int(df["date"].nunique()), dropped)
    return df, rep


def load_folder(folder: str | Path, symbols: list[str] | None = None) -> tuple[dict[str, pd.DataFrame], list[DataReport]]:
    folder = Path(folder)
    files = sorted(p for p in folder.iterdir()
                   if p.name.lower().endswith((".csv", ".csv.gz", ".xlsx")))
    wanted = {s.upper() for s in symbols} if symbols else None
    data, reports = {}, []
    for p in files:
        sym = symbol_from_path(p)
        if wanted and sym not in wanted:
            continue
        df, rep = load_symbol(p)
        if len(df):
            data[sym] = df
            reports.append(rep)
    return data, reports


def median_daily_turnover(df: pd.DataFrame, start=None, end=None) -> float:
    d = df
    if start is not None:
        d = d[d["date"] >= pd.Timestamp(start)]
    if end is not None:
        d = d[d["date"] < pd.Timestamp(end)]
    if d.empty:
        return 0.0
    turnover = (d["close"] * d["volume"]).groupby(d["date"]).sum()
    return float(turnover.median())


def liquid_universe(data: dict[str, pd.DataFrame], top_n: int, start=None, end=None,
                    min_price: float = 50.0, max_price: float = 5000.0) -> list[str]:
    """Rank symbols by median daily turnover over [start, end) only.

    Use a window that ends before any test period so the universe is not
    chosen with hindsight. The price band keeps share counts sensible for a
    small account (very high-priced stocks make 1-share position sizing lumpy).
    """
    ranked = []
    for sym, df in data.items():
        d = df if start is None else df[df["date"] >= pd.Timestamp(start)]
        d = d if end is None else d[d["date"] < pd.Timestamp(end)]
        if d.empty:
            continue
        px = float(d["close"].median())
        if not (min_price <= px <= max_price):
            continue
        ranked.append((median_daily_turnover(df, start, end), sym))
    ranked.sort(reverse=True)
    return [s for _, s in ranked[:top_n]]

"""Shared data, signal, cost and deterministic event primitives."""
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo
import hashlib, json
import pandas as pd

PAIRS = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD")
PAIR_DIRECTION = {"EURUSD": -1, "GBPUSD": -1, "USDJPY": 1, "AUDUSD": -1}
BENCHMARKS = {"EURUSD": ("Eurozone", "^STOXX50E"), "GBPUSD": ("United Kingdom", "^FTSE"), "USDJPY": ("Japan", "^N225"), "AUDUSD": ("Australia", "^AXJO")}
SP500 = "^GSPC"
LONDON = ZoneInfo("Europe/London")

def normalize_fx(df):
    """Validate and normalize canonical UTC OHLC without forward filling."""
    out = df.copy()
    ts = "timestamp_utc" if "timestamp_utc" in out else out.index.name or "timestamp"
    if ts in out: out[ts] = pd.to_datetime(out[ts], utc=True)
    else: out = out.reset_index().rename(columns={out.index.name or "index": "timestamp_utc"}); out["timestamp_utc"] = pd.to_datetime(out["timestamp_utc"], utc=True)
    required = {"timestamp_utc", "open", "high", "low", "close"}
    missing = required - set(out.columns)
    if missing: raise ValueError(f"missing OHLC columns: {sorted(missing)}")
    if out.duplicated("timestamp_utc").any(): raise ValueError("duplicate timestamps")
    if ((out[["open","high","low","close"]] <= 0).any().any() or (out.high < out.low).any()): raise ValueError("malformed OHLC")
    out["timestamp_london"] = out.timestamp_utc.dt.tz_convert(LONDON)
    return out.sort_values("timestamp_utc").reset_index(drop=True)

def direction_for(pair, z_score):
    if abs(float(z_score)) <= 1.0:
        return 0
    return PAIR_DIRECTION[pair] * (1 if float(z_score) > 0 else -1)

def build_signals(equities, output, threshold=1.0):
    """Build signals using the second-to-last valid local-equity day cutoff."""
    rows=[]; eq=equities.copy(); eq["date"]=pd.to_datetime(eq["date"]).dt.date
    for month, g in eq.groupby(eq.date.map(lambda x: x.replace(day=1))):
        g=g.sort_values("date"); valid_dates=sorted(set(g[g.symbol.isin([SP500]+[x[1] for x in BENCHMARKS.values()])].date)); cutoff=valid_dates[-2] if len(valid_dates)>1 else valid_dates[-1]
        for pair,(market,symbol) in BENCHMARKS.items():
            local=g[g.symbol==symbol]; us=g[g.symbol==SP500]
            if local.empty or us.empty: continue
            lr=float(local[local.date<=cutoff].close.iloc[-1]/local[local.date<=cutoff].close.iloc[0]-1)
            ur=float(us[us.date<=cutoff].close.iloc[-1]/us[us.date<=cutoff].close.iloc[0]-1)
            rel=lr-ur
            hist=pd.Series([x["relative_return"] for x in rows if x["pair"]==pair and x["month"]<str(month)])
            vol=float(hist.tail(12).std(ddof=1)) if len(hist.tail(12))>=3 else float("nan")
            z=rel/vol if vol and pd.notna(vol) else 0.0
            rows.append({"month":str(month),"pair":pair,"local_market":market,"local_symbol":symbol,"benchmark_symbol":SP500,"signal_cutoff_date":str(cutoff),"local_return":lr,"benchmark_return":ur,"relative_return":rel,"rolling_relative_vol":vol,"z_score":z,"direction":direction_for(pair,z),"quarter_end":month.month%3==0,"year_end":month.month==12,"dataset_partition":"development" if month.year<=2022 else "holdout"})
    outdf=pd.DataFrame(rows); Path(output).parent.mkdir(parents=True,exist_ok=True); outdf.to_csv(output,index=False); return outdf

def cost_breakdown(gross_return, cost_bps, notional=1.0):
    cost=float(cost_bps)/10000.0; return {"gross_return":float(gross_return),"spread_cost":cost*notional,"commission_cost":0.0,"slippage_cost":0.0,"net_return":float(gross_return)-cost*notional}

def sha256_file(path):
    h=hashlib.sha256();
    with open(path,"rb") as f:
        for b in iter(lambda:f.read(1<<20),b""): h.update(b)
    return h.hexdigest()

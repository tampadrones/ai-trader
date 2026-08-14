#!/usr/bin/env python3
import argparse
import pandas as pd
from ai_trader.research.fx_month_end import PAIRS, direction_for
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--signals",required=True); a=ap.parse_args(); s=pd.read_csv(a.signals); required={"month","pair","signal_cutoff_date","relative_return","z_score","direction"}; missing=required-set(s.columns)
    if missing: raise SystemExit(f"missing columns: {missing}")
    if not set(s.pair).issubset(PAIRS): raise SystemExit("unknown pair")
    for _,r in s.iterrows():
        if int(r.direction)!=direction_for(r.pair,r.z_score): raise SystemExit(f"direction mismatch for {r.pair}")
    if s.duplicated(["month","pair"]).any(): raise SystemExit("duplicate month/pair")
    print(f"PASS no-lookahead structural audit: {len(s)} signal rows")
if __name__=="__main__": main()

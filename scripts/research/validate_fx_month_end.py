#!/usr/bin/env python3
import argparse, math
from pathlib import Path
import pandas as pd
def metrics(df):
    r=pd.to_numeric(df.net_return,errors="coerce").dropna(); eq=(1+r).cumprod(); dd=eq/eq.cummax()-1
    return {"trades":len(r),"net_return":float(eq.iloc[-1]-1) if len(r) else 0.0,"mean_return":float(r.mean()) if len(r) else 0.0,"win_rate":float((r>0).mean()) if len(r) else 0.0,"sharpe":float(r.mean()/r.std(ddof=1)*math.sqrt(12)) if len(r)>1 and r.std(ddof=1) else 0.0,"max_drawdown":float(dd.min()) if len(dd) else 0.0,"break_even_cost_bps":float(df.gross_return.sum()/len(r)*10000) if len(r) else 0.0}
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--trades",required=True); ap.add_argument("--output",required=True); a=ap.parse_args(); d=pd.read_csv(a.trades); Path(a.output).parent.mkdir(parents=True,exist_ok=True); pd.DataFrame([metrics(d)]).to_csv(a.output,index=False); print(metrics(d))
if __name__=="__main__": main()

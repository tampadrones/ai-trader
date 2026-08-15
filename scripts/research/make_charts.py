#!/usr/bin/env python3
import argparse
from pathlib import Path
import pandas as pd
import matplotlib.pyplot as plt
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--root',required=True); a=ap.parse_args(); root=Path(a.root); d=pd.read_csv(root/'deterministic_development_trades.csv'); h=pd.read_csv(root/'deterministic_holdout_trades.csv')
    for name,x in [('equity_curve',pd.concat([d,h])),('drawdown',pd.concat([d,h]))]:
        r=x.net_return.astype(float); y=(1+r).cumprod(); y=y/y.cummax()-1 if name=='drawdown' else y; plt.figure(); plt.plot(y); plt.title(name); plt.tight_layout(); plt.savefig(root/f'{name}.png'); plt.close()
    cost=pd.read_csv(root/'cost_sensitivity.csv'); plt.figure(); plt.plot(cost.cost_bps,cost.net_return,marker='o'); plt.axhline(0,color='black'); plt.savefig(root/'cost_sensitivity.png'); plt.close()
    comp=pd.read_csv(root/'development_vs_holdout.csv'); plt.figure(); plt.bar(comp.partition,comp.net_return); plt.savefig(root/'development_vs_holdout.png'); plt.close()
if __name__=='__main__': main()

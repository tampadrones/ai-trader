#!/usr/bin/env python3
import argparse
from pathlib import Path
import numpy as np, pandas as pd
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--trades',required=True); ap.add_argument('--output',required=True); ap.add_argument('--n',type=int,default=10000); a=ap.parse_args(); r=pd.read_csv(a.trades).net_return.dropna().to_numpy(); rng=np.random.default_rng(42); vals=np.array([(1+rng.choice(r,len(r),replace=True)).prod()-1 for _ in range(a.n)]); pd.DataFrame([{'observed':(1+r).prod()-1,'ci95_low':np.quantile(vals,.025),'ci95_high':np.quantile(vals,.975),'n':a.n,'seed':42}]).to_csv(a.output,index=False)
if __name__=='__main__': main()

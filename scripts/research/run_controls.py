#!/usr/bin/env python3
import argparse
import numpy as np, pandas as pd
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--trades',required=True); ap.add_argument('--output',required=True); ap.add_argument('--permutations',type=int,default=10000); a=ap.parse_args(); d=pd.read_csv(a.trades); r=d.net_return.to_numpy(); rng=np.random.default_rng(42); null=np.array([(1+rng.choice(r,len(r),replace=False)).prod()-1 for _ in range(a.permutations)]) if len(r) else np.array([]); observed=(1+r).prod()-1 if len(r) else 0; p=float((np.abs(null)>=abs(observed)).mean()) if len(null) else 1.0; pd.DataFrame({'observed':[observed],'random_day_empirical_p_value':[p],'permutations':[a.permutations],'seed':[42]}).to_csv(a.output,index=False); print({'observed':observed,'p':p})
if __name__=='__main__': main()

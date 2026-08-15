#!/usr/bin/env python3
import argparse
from pathlib import Path
import pandas as pd

def summary(g):
    r=g.net_return.astype(float); eq=(1+r).cumprod()
    return pd.Series({'trades':len(g),'net_return':eq.iloc[-1]-1 if len(g) else 0.0,'mean_return':r.mean() if len(g) else 0.0,'win_rate':(r>0).mean() if len(g) else 0.0,'gross_return':g.gross_return.sum() if len(g) else 0.0})
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--root',required=True); a=ap.parse_args(); root=Path(a.root); d=pd.read_csv(root/'deterministic_development_trades.csv'); h=pd.read_csv(root/'deterministic_holdout_trades.csv')
    frames=[]
    for part,x in [('development',d),('holdout',h)]:
        x=x.copy(); x['partition']=part; frames.append(x)
        x.groupby('pair',dropna=False).apply(summary,include_groups=False).reset_index().to_csv(root/f'{part}_pair_results.csv',index=False)
        x['year']=pd.to_datetime(x.event_date).dt.year; x.groupby('year').apply(summary,include_groups=False).reset_index().to_csv(root/f'{part}_yearly_results.csv',index=False)
        x['period']=x.quarter_end.map(lambda q:'quarter_end' if q else ('year_end' if False else 'ordinary')); x.loc[x.year_end,'period']='year_end'; x.groupby('period').apply(summary,include_groups=False).reset_index().to_csv(root/f'{part}_quarter_end_analysis.csv',index=False)
    allx=pd.concat(frames,ignore_index=True); allx.groupby('partition').apply(summary,include_groups=False).reset_index().to_csv(root/'development_vs_holdout.csv',index=False)
    inv=h.copy(); inv['gross_return']=-inv.gross_return; inv['net_return']=-inv.net_return; summary(inv).to_frame().T.to_csv(root/'inverted_signal_results.csv',index=False)
    rows=[]
    for b in [0,1,2,5,10]:
        x=d.copy(); x['net_return']=x.gross_return-b/10000; rows.append({'cost_bps':b,**summary(x).to_dict()})
    pd.DataFrame(rows).to_csv(root/'cost_sensitivity.csv',index=False)
if __name__=='__main__': main()

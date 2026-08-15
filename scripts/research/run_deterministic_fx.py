#!/usr/bin/env python3
"""Run the frozen event control on normalized 5-minute CSV bars."""
import argparse
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
from ai_trader.research.fx_month_end import cost_breakdown
LONDON=ZoneInfo('Europe/London')
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--root',required=True); ap.add_argument('--signals',required=True); ap.add_argument('--output',required=True); ap.add_argument('--start',default='1900-01-01'); ap.add_argument('--end',default='2100-01-01'); ap.add_argument('--cost-bps',type=float,default=2); ap.add_argument('--entry-london',default='15:00'); ap.add_argument('--exit-london',default='16:05'); a=ap.parse_args()
    sig=pd.read_csv(a.signals); sig.month=pd.to_datetime(sig.month); sig=sig[(sig.month>=a.start)&(sig.month<=a.end)&(sig.direction!=0)]; rows=[]
    for pair,g in sig.groupby('pair'):
        files=sorted(Path(a.root,'data/fx_parquet',pair).glob('*.csv'))
        if not files: continue
        bars=pd.concat([pd.read_csv(f) for f in files],ignore_index=True); bars.timestamp_utc=pd.to_datetime(bars.timestamp_utc,utc=True,format='mixed'); bars['london']=bars.timestamp_utc.dt.tz_convert(LONDON); bars['date']=bars.london.dt.date; bars=bars.sort_values('london').set_index('london'); month_dates={m:sorted(set(x.date)) for m,x in bars.groupby(bars.date.map(lambda d: pd.Timestamp(d).to_period('M')))}
        for _,s in g.iterrows():
            month=s.month.to_period('M'); dates=month_dates.get(month, [])
            if not dates: continue
            event=dates[-1]; entry=pd.Timestamp(f'{event} {a.entry_london}',tz=LONDON); exit_=pd.Timestamp(f'{event} {a.exit_london}',tz=LONDON)
            eb=bars.iloc[bars.index.get_indexer([entry],method='nearest')[0]]; xb=bars.iloc[bars.index.get_indexer([exit_],method='nearest')[0]]
            gross=int(s.direction)*(float(xb.close)/float(eb.close)-1); c=cost_breakdown(gross,a.cost_bps)
            rows.append({**s.to_dict(),'event_date':str(event),'entry_timestamp_utc':eb.timestamp_utc.isoformat(),'exit_timestamp_utc':xb.timestamp_utc.isoformat(),'entry_price':eb.close,'exit_price':xb.close,'gross_return':gross,'net_return':c['net_return'],'spread_cost':c['spread_cost'],'commission_cost':0.0,'slippage_cost':0.0,'holding_minutes':(xb.name-eb.name).total_seconds()/60})
    out=pd.DataFrame(rows); Path(a.output).parent.mkdir(parents=True,exist_ok=True); out.to_csv(a.output,index=False); print(f'events={len(out)} net_return={(1+out.net_return).prod()-1 if len(out) else 0:.6f}')
if __name__=='__main__': main()

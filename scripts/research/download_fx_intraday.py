#!/usr/bin/env python3
"""Resumable Dukascopy downloader; raw files are never fabricated."""
import argparse, csv, hashlib, time, io, zipfile, calendar
from datetime import date, timedelta, datetime
from zoneinfo import ZoneInfo
from pathlib import Path
import requests

DUKA={"EURUSD":"EURUSD","GBPUSD":"GBPUSD","USDJPY":"USDJPY","AUDUSD":"AUDUSD"}
def fetch_day(pair, day, root):
    url=f"https://datafeed.dukascopy.com/datafeed/{DUKA[pair]}/{day.year:04d}/{day.month-1:02d}/{day.day:02d}/BID_candles_min_1.bi5"
    raw=root/"data/fx_raw"/pair/f"{day.isoformat()}.bi5"; raw.parent.mkdir(parents=True,exist_ok=True)
    if raw.exists() and raw.stat().st_size: return raw,"cached"
    for attempt in range(4):
        try:
            r=requests.get(url,timeout=30); r.raise_for_status()
            if not r.content: raise ValueError("empty response")
            tmp=raw.with_suffix(".tmp"); tmp.write_bytes(r.content); tmp.replace(raw); return raw,"downloaded"
        except Exception:
            if attempt==3: return raw,"failed"
            time.sleep(2**attempt)
    return raw,"failed"
def fetch_forexite(day, root):
    """Forexite daily ZIP fallback; source file contains 1-minute OHLC."""
    raw=root/"data/fx_raw"/"forexite"/f"{day.isoformat()}.zip"; raw.parent.mkdir(parents=True,exist_ok=True)
    if raw.exists() and raw.stat().st_size: return raw,"cached"
    url=f"https://www.forexite.com/free_forex_quotes/{day.year:04d}/{day.month:02d}/{day.day:02d}{day.month:02d}{str(day.year)[2:]}.zip"
    try:
        r=requests.get(url,timeout=30); r.raise_for_status(); raw.write_bytes(r.content); return raw,"downloaded"
    except Exception: return raw,"failed"
def extract_5m(zip_path, pair, day, root):
    out=root/"data/fx_parquet"/pair/f"{day.isoformat()}.csv"; out.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(zip_path) as z, z.open(z.namelist()[0]) as f:
        rows=[]; reader=csv.DictReader(io.TextIOWrapper(f,encoding="utf-8"))
        for row in reader:
            if row["<TICKER>"]!=pair: continue
            minute=int(row["<TIME>"][:2])*60+int(row["<TIME>"][2:4]); bucket=minute//5*5
            rows.append((bucket,row))
    grouped={}
    for bucket,row in rows: grouped.setdefault(bucket,[]).append(row)
    with out.open("w",newline="") as f:
        w=csv.writer(f); w.writerow(["timestamp_utc","open","high","low","close"])
        for bucket,items in sorted(grouped.items()):
            hh,mm=divmod(bucket,60); local=datetime(day.year,day.month,day.day,hh,mm,tzinfo=ZoneInfo("Europe/Berlin")); ts=local.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00","Z")
            w.writerow([ts,items[0]["<OPEN>"],max(x["<HIGH>"] for x in items),min(x["<LOW>"] for x in items),items[-1]["<CLOSE>"]])
    return out,len(grouped)
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--root",required=True); ap.add_argument("--pairs",default=','.join(DUKA)); ap.add_argument("--start",required=True); ap.add_argument("--end",required=True); ap.add_argument("--source",choices=["auto","dukascopy","forexite"],default="auto"); ap.add_argument("--month-end-windows",action="store_true",help="download the final three weekdays of each month only"); a=ap.parse_args()
    root=Path(a.root); meta=root/"data/metadata"; meta.mkdir(parents=True,exist_ok=True); manifest=meta/"fx_manifest.csv"; exists=manifest.exists(); f=manifest.open("a",newline=""); fields=["pair","date","source","raw_path","clean_path","row_count","checksum","download_status"]; w=csv.DictWriter(f,fieldnames=fields)
    if not exists: w.writeheader()
    d=date.fromisoformat(a.start); end=date.fromisoformat(a.end)
    dates=[]
    if a.month_end_windows:
        cursor=date(d.year,d.month,1)
        while cursor<=end:
            last=date(cursor.year,cursor.month,calendar.monthrange(cursor.year,cursor.month)[1]); candidates=[]
            for n in range(10):
                x=last-timedelta(days=n)
                if x.weekday()<5: candidates.append(x)
                if len(candidates)==3: break
            dates.extend(reversed(candidates)); cursor=(date(cursor.year+1,1,1) if cursor.month==12 else date(cursor.year,cursor.month+1,1))
        dates=[x for x in dates if d<=x<=end]
    else:
        while d<=end: dates.append(d); d+=timedelta(days=1)
    for d in dates:
        for pair in a.pairs.split(','):
            raw,status=fetch_day(pair,d,root) if a.source != "forexite" else (Path(""),"failed"); source="dukascopy"
            if status=="failed":
                raw,status=fetch_forexite(d,root); source="forexite"
            digest=hashlib.sha256(raw.read_bytes()).hexdigest() if raw.exists() and status!="failed" else ""
            clean=""; count=0
            if source=="forexite" and status!="failed":
                clean,count=extract_5m(raw,pair,d,root)
            w.writerow({"pair":pair,"date":d.isoformat(),"source":source,"raw_path":str(raw),"clean_path":str(clean),"row_count":count,"checksum":digest,"download_status":status}); f.flush()
        d+=timedelta(days=1)
    f.close()
if __name__=="__main__": main()

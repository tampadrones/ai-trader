#!/usr/bin/env python3
import argparse, json
from pathlib import Path
import pandas as pd
from ai_trader.research.fx_month_end import build_signals, sha256_file
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--equities",required=True); ap.add_argument("--output",default="data/signals/fx_month_end/signals.csv"); a=ap.parse_args(); out=build_signals(pd.read_csv(a.equities),a.output); Path(a.output).with_name("signal_metadata.json").write_text(json.dumps({"threshold":1.0,"cutoff":"second-to-last valid equity trading day","timezone":"Europe/London","sha256":sha256_file(a.output),"rows":len(out)},indent=2))
if __name__=="__main__": main()

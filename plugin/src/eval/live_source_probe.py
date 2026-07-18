#!/usr/bin/env python3
"""Optional network probe; checks URL survival, never changes evidence meaning."""
from __future__ import annotations
import argparse, json, ssl, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--output'); ap.add_argument('--timeout',type=float,default=8); args=ap.parse_args()
 sources=json.loads((ROOT/'references/public_sources.json').read_text())['sources']; rows=[]
 ctx=ssl.create_default_context()
 for src in sources:
  req=urllib.request.Request(src['url'],headers={'User-Agent':'Mozilla/5.0 SeedLedgerSourceProbe/1.0'})
  try:
   with urllib.request.urlopen(req,timeout=args.timeout,context=ctx) as res: status=res.status; final=res.geturl(); error=None
  except urllib.error.HTTPError as exc: status=exc.code; final=exc.geturl(); error=f'HTTPError {exc.code}'
  except Exception as exc: status=None; final=None; error=f'{type(exc).__name__}: {exc}'
  rows.append({'source_id':src['source_id'],'url':src['url'],'status':status,'final_url':final,'reachable':status is not None and 200<=status<400,'error':error})
 result={'probed_at':datetime.now(timezone.utc).isoformat(),'note':'Reachability does not prove a candidate metric or causal effect.','results':rows}
 text=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
 if args.output: Path(args.output).write_text(text,encoding='utf-8')
 print(text,end=''); return 0 if all(x['reachable'] for x in rows) else 1
if __name__=='__main__': raise SystemExit(main())

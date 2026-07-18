#!/usr/bin/env python3
"""Create a deterministic submission archive from the current folder."""
from __future__ import annotations
import hashlib, json, stat, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
TARGET=ROOT/'submission_메디테라피6.zip'
SKIP_PARTS={'__pycache__','.DS_Store','.pytest_cache'}

def files():
 roots=[ROOT/'README.md',ROOT/'answers.md',ROOT/'DESIGN.md',ROOT/'src',ROOT/'logs']
 out=[]
 for item in roots:
  if item.is_file(): out.append(item)
  elif item.is_dir():
   out.extend(p for p in item.rglob('*') if p.is_file())
 return sorted(p for p in out if not any(x in SKIP_PARTS for x in p.parts) and p.suffix not in {'.pyc','.pyo'})

def main():
 rows=[]
 with zipfile.ZipFile(TARGET,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
  for path in files():
   data=path.read_bytes(); arc=path.relative_to(ROOT).as_posix()
   info=zipfile.ZipInfo(arc,date_time=(2026,7,10,0,0,0)); info.compress_type=zipfile.ZIP_DEFLATED
   info.external_attr=(stat.S_IFREG | (0o755 if path.suffix=='.py' else 0o644)) << 16
   z.writestr(info,data); rows.append({'path':arc,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
 print(json.dumps({'archive':str(TARGET),'file_count':len(rows),'bytes':TARGET.stat().st_size,'files':rows},ensure_ascii=False,indent=2))
if __name__=='__main__': main()

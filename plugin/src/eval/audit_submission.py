#!/usr/bin/env python3
"""Audit source tree and deterministic ZIP correspondence without altering files."""
from __future__ import annotations
import argparse, hashlib, json, re, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
DEFAULT_ZIP=ROOT/'submission_메디테라피6.zip'
SKIP_PARTS={'__pycache__','.DS_Store','.pytest_cache'}
# sk- 탐지는 경계 인식형: 독립 토큰(실키 형태, 길이 상한 62)만 잡고, 세션 로그의 암호화 블롭
# (긴 base64/base64url 연쇄) 내부 우연 일치는 제외한다. '='는 KEY=sk-... 노출을 잡기 위해 경계로 허용.
SECRET_PATTERNS=[re.compile(rb'(?<![A-Za-z0-9+/_-])sk-[A-Za-z0-9_-]{18,62}(?![A-Za-z0-9+/=_-])'),re.compile(rb'AKIA[0-9A-Z]{16}'),re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')]

def expected_files():
 roots=[ROOT/'README.md',ROOT/'answers.md',ROOT/'DESIGN.md',ROOT/'src',ROOT/'logs']; out=[]
 for item in roots:
  if item.is_file(): out.append(item)
  elif item.is_dir(): out += [p for p in item.rglob('*') if p.is_file()]
 return sorted(p for p in out if not any(x in SKIP_PARTS for x in p.parts) and p.suffix not in {'.pyc','.pyo'})

def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--zip',default=str(DEFAULT_ZIP)); ap.add_argument('--folder-only',action='store_true'); ap.add_argument('--require-raw-logs',action='store_true'); args=ap.parse_args()
 errors=[]; warnings=[]
 for rel in ('README.md','answers.md','src/.codex-plugin/plugin.json','src/.mcp.json','src/skills/evidence-first-seeding/SKILL.md'):
  if not (ROOT/rel).is_file(): errors.append(f'missing {rel}')
 try:
  manifest=json.loads((ROOT/'src/.codex-plugin/plugin.json').read_text()); mcp=json.loads((ROOT/'src/.mcp.json').read_text())
  if manifest.get('name') not in mcp.get('mcpServers',{}): errors.append('manifest name does not match .mcp server key')
  if manifest.get('mcpServers')!='./.mcp.json' or manifest.get('skills')!='./skills/': errors.append('manifest component paths are inconsistent')
 except Exception as exc: errors.append(f'manifest parse: {exc}')
 files=expected_files()
 for path in files:
  data=path.read_bytes()
  if any(p.search(data) for p in SECRET_PATTERNS): errors.append(f'possible secret in {path.relative_to(ROOT)}')
  if path.name in {'.env','.env.local'}: errors.append(f'forbidden env file {path.relative_to(ROOT)}')
 raw=[p for p in (ROOT/'logs').glob('*') if p.is_file() and p.name!='RAW_LOG_REQUIRED.txt' and p.suffix in {'.md','.txt','.json','.jsonl'}]
 if not raw:
  message='raw AI conversation log is not present; leader must add unedited original before final submission'
  (errors if args.require_raw_logs else warnings).append(message)
 runtime_memory=ROOT/'src/data/state/decision_memory.jsonl'
 if runtime_memory.is_file() and runtime_memory.stat().st_size:
  errors.append('runtime decision memory must not be shipped; use an external state path and remove src/data/state/decision_memory.jsonl')
 archive=Path(args.zip)
 zip_summary=None
 if not args.folder_only:
  if not archive.is_file(): errors.append(f'missing archive {archive}')
  else:
   expected={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
   with zipfile.ZipFile(archive) as z:
    actual_names=[x.filename for x in z.infolist() if not x.is_dir()]
    actual={name:hashlib.sha256(z.read(name)).hexdigest() for name in actual_names}
   missing=sorted(set(expected)-set(actual)); extra=sorted(set(actual)-set(expected)); changed=sorted(k for k in set(expected)&set(actual) if expected[k]!=actual[k])
   if missing: errors.append(f'zip missing: {missing}')
   if extra: errors.append(f'zip extra: {extra}')
   if changed: errors.append(f'zip content mismatch: {changed}')
   zip_summary={'path':str(archive),'file_count':len(actual),'missing':missing,'extra':extra,'changed':changed}
 result={'status':'PASS' if not errors else 'FAIL','root':str(ROOT),'source_file_count':len(files),'zip':zip_summary,'errors':errors,'warnings':warnings}
 print(json.dumps(result,ensure_ascii=False,indent=2)); return 1 if errors else 0
if __name__=='__main__': raise SystemExit(main())

#!/usr/bin/env python3
"""SeedLedger AX v3: trusted-policy, commit-before-reveal seeding decisions."""
from __future__ import annotations
import hashlib, json, math, os, re, unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist
from typing import Any
from urllib.parse import urlparse, unquote

ROOT=Path(__file__).resolve().parents[1]
POLICY_PATH=ROOT/'references/compliance_policy.json'
DEFAULT_TRUSTED_REGISTRY_PATH=ROOT/'references/trusted_product_registry.json'
REQUIRED_SIGNALS=('audience_fit','median_views','median_engagement_rate','prior_experiments')
PRODUCTION_SIGNAL_SOURCES={
 'audience_fit':{'platform_export','experiment_log','user_attested'},
 'median_views':{'platform_export','experiment_log'},
 'median_engagement_rate':{'platform_export','experiment_log'},
 'prior_experiments':{'experiment_log','platform_export'},
}

class ValidationError(ValueError):
 def __init__(self,errors:list[str]): self.errors=errors; super().__init__('; '.join(errors))

def canonical_json(value:Any)->str: return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def digest(value:Any)->str: return hashlib.sha256(canonical_json(value).encode()).hexdigest()
def file_sha256(path:Path)->str:
 h=hashlib.sha256()
 with path.open('rb') as f:
  for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
 return h.hexdigest()
def normalize_text(value:str)->str: return ' '.join(unicodedata.normalize('NFKC',value).split()).strip()
def normalize_value(value:Any)->Any:
 if isinstance(value,str): return normalize_text(value)
 if isinstance(value,(int,float)) and not isinstance(value,bool):
  return int(value) if float(value).is_integer() else float(value)
 return value
def content_digest(value:Any)->str: return digest(normalize_value(value))
def _nonempty(v:Any)->bool: return isinstance(v,str) and bool(v.strip())
def _number(v:Any,lo:float|None=None,hi:float|None=None)->bool:
 if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v): return False
 return (lo is None or v>=lo) and (hi is None or v<=hi)
def parse_dt(raw:Any,field:str,errors:list[str]|None=None)->datetime|None:
 try:
  if not isinstance(raw,str): raise ValueError
  d=datetime.fromisoformat(raw.replace('Z','+00:00'))
  if d.tzinfo is None: raise ValueError
  return d.astimezone(timezone.utc)
 except (ValueError,TypeError):
  if errors is not None: errors.append(f'{field}: timezone-aware ISO-8601 required')
  return None

def resolve_path(raw:str)->Path:
 value=raw.replace('${PLUGIN_ROOT}',str(ROOT))
 if value.startswith('file://'): value=unquote(urlparse(value).path)
 return Path(value).expanduser().resolve()
def within(path:Path,roots:list[Path])->bool:
 return any(path==root or root in path.parents for root in roots)
def hostname_allowed(url:str,domains:list[str])->bool:
 host=(urlparse(url).hostname or '').lower().rstrip('.')
 return any(host==d.lower().rstrip('.') or host.endswith('.'+d.lower().rstrip('.')) for d in domains)

def trusted_registry_path()->Path:
 return Path(os.environ.get('SEEDLEDGER_TRUSTED_PRODUCT_REGISTRY',str(DEFAULT_TRUSTED_REGISTRY_PATH))).expanduser().resolve()

def trusted_registry_display_path()->str:
 path=trusted_registry_path()
 try: return path.relative_to(ROOT).as_posix()
 except ValueError: return os.path.relpath(path,ROOT).replace(os.sep,'/')

def load_trusted_registry()->dict[str,Any]:
 path=trusted_registry_path()
 try: registry=json.loads(path.read_text(encoding='utf-8'))
 except (OSError,json.JSONDecodeError) as exc: raise ValidationError([f'TRUSTED_PRODUCT_REGISTRY_UNAVAILABLE:{exc}'])
 if not isinstance(registry,dict) or registry.get('registry_version')!='1.0' or not isinstance(registry.get('products'),dict):
  raise ValidationError(['TRUSTED_PRODUCT_REGISTRY_INVALID'])
 return registry

def trusted_product_policy(product_id:str)->dict[str,Any]:
 product=load_trusted_registry()['products'].get(product_id)
 if not isinstance(product,dict): raise ValidationError([f'UNTRUSTED_PRODUCT_ID:{product_id}'])
 metrics=product.get('allowed_primary_metrics')
 if not isinstance(metrics,list) or not metrics or not all(_nonempty(x) and x==x.strip() for x in metrics) or len(metrics)!=len(set(metrics)):
  raise ValidationError([f'TRUSTED_PRODUCT_REGISTRY_INVALID_PRIMARY_METRICS:{product_id}'])
 return product

def trusted_claim_policy(product_id:str,claim_id:str)->dict[str,Any]:
 product=trusted_product_policy(product_id); claim=(product.get('approved_claims') or {}).get(claim_id)
 if not isinstance(claim,dict): raise ValidationError([f'UNTRUSTED_CLAIM_ID:{product_id}:{claim_id}'])
 return claim

def semantic_portfolio(raw:dict[str,Any])->dict[str,Any]:
 """Decision identity with presentation-only caller metadata removed.

 The remaining fields can change validation, gating, priority, allocation, or the
 preregistered experiment.  Renaming labels must never buy another entropy draw.
 """
 value=json.loads(json.dumps(raw,ensure_ascii=False)); value.pop('demo_disclosure',None)
 for field in ('campaign_id','objective'): value['campaign'].pop(field,None)
 for evidence in value.get('evidence',[]): evidence.pop('source_label',None)
 for candidate in value.get('candidates',[]):
  candidate.pop('candidate_id',None)
  for field in ('platform','handle','follower_band','audience_segment'): (candidate.get('creator') or {}).pop(field,None)
  (candidate.get('proposal') or {}).pop('hook_id',None)
 value['candidates']=sorted(value.get('candidates',[]),key=lambda x:(x.get('creator') or {}).get('stable_creator_id',''))
 value['claims']=sorted(value.get('claims',[]),key=lambda x:x.get('claim_id',''))
 value['evidence']=sorted(value.get('evidence',[]),key=lambda x:x.get('evidence_id',''))
 return value

def portfolio_fingerprint(raw:dict[str,Any])->str:
 return digest(semantic_portfolio(raw))

def randomization_namespace(raw:dict[str,Any])->dict[str,Any]:
 """Stable experiment identity: product + metric + cohort + measurement window."""
 campaign=raw['campaign']; start=parse_dt(raw['as_of'],'as_of')
 if start is None: raise ValidationError(['as_of: timezone-aware ISO-8601 required'])
 material={
  'protocol':'seedledger-randomization-namespace-v1',
  'product_id':campaign['product_id'],
  'primary_metric':campaign['primary_metric'],
  'stable_creator_ids':sorted(x['creator']['stable_creator_id'] for x in raw['candidates']),
  'window_start':start.isoformat(),
  'window_end':(start+timedelta(days=campaign['attribution_window_days'])).isoformat(),
 }
 return {'randomization_namespace_id':'namespace_'+digest(material)[:24],**material}

def validate_input(raw:Any)->dict[str,Any]:
 errors=[]
 if not isinstance(raw,dict): raise ValidationError(['$: JSON object required'])
 allowed={'schema_version','mode','as_of','demo_disclosure','campaign','claims','evidence','candidates'}
 if set(raw)-allowed: errors.append(f'$: unknown fields {sorted(set(raw)-allowed)}')
 if raw.get('schema_version')!='2.0': errors.append("schema_version: must equal '2.0'")
 mode=raw.get('mode')
 if mode not in {'demo','production'}: errors.append('mode: demo or production required')
 as_of=parse_dt(raw.get('as_of'),'as_of',errors)
 campaign=raw.get('campaign') if isinstance(raw.get('campaign'),dict) else {}; 
 if not campaign: errors.append('campaign: object required')
 campaign_allowed={'campaign_id','product_id','product_name','currency','total_budget','objective','primary_metric','attribution_window_days','minimum_cell_budget','holdout_fraction','max_creator_share','allowed_input_roots','priority_weights','normalization','experiment'}
 if set(campaign)-campaign_allowed: errors.append(f'campaign: unknown fields {sorted(set(campaign)-campaign_allowed)}')
 for key in ('campaign_id','product_id','product_name','objective','primary_metric'):
  if not _nonempty(campaign.get(key)): errors.append(f'campaign.{key}: non-empty string required')
 if campaign.get('currency')!='KRW': errors.append('campaign.currency: KRW required')
 for key in ('total_budget','minimum_cell_budget'):
  if not isinstance(campaign.get(key),int) or isinstance(campaign.get(key),bool) or campaign.get(key,0)<1: errors.append(f'campaign.{key}: positive integer KRW required')
 if not isinstance(campaign.get('attribution_window_days'),int) or not 1<=campaign.get('attribution_window_days',0)<=90: errors.append('campaign.attribution_window_days: integer 1..90 required')
 if not _number(campaign.get('holdout_fraction'),.1,.5): errors.append('campaign.holdout_fraction: 0.1..0.5 required')
 if not _number(campaign.get('max_creator_share'),.1,1): errors.append('campaign.max_creator_share: 0.1..1 required')
 roots_raw=campaign.get('allowed_input_roots')
 if not isinstance(roots_raw,list) or not roots_raw or not all(_nonempty(x) for x in roots_raw): errors.append('campaign.allowed_input_roots: non-empty path array required')
 weights=campaign.get('priority_weights')
 if not isinstance(weights,dict) or set(weights)!={'audience_fit','delivery_signal','learning_priority'} or any(not _number(x,0,1) for x in (weights or {}).values()) or abs(sum((weights or {}).values())-1)>1e-9: errors.append('campaign.priority_weights: exact keys, values 0..1, sum 1 required')
 norm=campaign.get('normalization') if isinstance(campaign.get('normalization'),dict) else {}
 if set(norm)-{'median_views_target','engagement_rate_target'}: errors.append(f'campaign.normalization: unknown fields {sorted(set(norm)-{"median_views_target","engagement_rate_target"})}')
 if not _number(norm.get('median_views_target'),1) or not _number(norm.get('engagement_rate_target'),.000001,1): errors.append('campaign.normalization: valid targets required')
 exp=campaign.get('experiment') if isinstance(campaign.get('experiment'),dict) else {}
 if set(exp)-{'baseline_event_rate','minimum_detectable_lift_absolute','alpha','power','max_randomized_units'}: errors.append(f'campaign.experiment: unknown fields {sorted(set(exp)-{"baseline_event_rate","minimum_detectable_lift_absolute","alpha","power","max_randomized_units"})}')
 if not _number(exp.get('baseline_event_rate'),.000001,.999999) or not _number(exp.get('minimum_detectable_lift_absolute'),.000001,.999999): errors.append('campaign.experiment: valid baseline and MDE required')
 elif exp['baseline_event_rate']+exp['minimum_detectable_lift_absolute']>=1: errors.append('campaign.experiment: baseline+MDE must be <1')
 if exp.get('alpha') not in {.01,.05,.1}: errors.append('campaign.experiment.alpha: .01/.05/.1 required')
 if exp.get('power') not in {.8,.9}: errors.append('campaign.experiment.power: .8/.9 required')
 if not isinstance(exp.get('max_randomized_units'),int) or exp.get('max_randomized_units',0)<2: errors.append('campaign.experiment.max_randomized_units: integer >=2 required')

 claims=raw.get('claims') if isinstance(raw.get('claims'),list) else []; evidence=raw.get('evidence') if isinstance(raw.get('evidence'),list) else []; candidates=raw.get('candidates') if isinstance(raw.get('candidates'),list) else []
 if not claims: errors.append('claims: non-empty array required')
 if not evidence: errors.append('evidence: non-empty array required')
 if not candidates: errors.append('candidates: non-empty array required')
 claim_ids=set(); evidence_ids=set(); creator_ids=set(); candidate_ids=set()
 for i,c in enumerate(claims):
  if not isinstance(c,dict): errors.append(f'claims[{i}]: object required'); continue
  if set(c)-{'claim_id','product_id','text','approved','approved_at','approved_by','evidence_ids'}: errors.append(f'claims[{i}]: unknown fields')
  cid=c.get('claim_id')
  if not _nonempty(cid) or cid in claim_ids: errors.append(f'claims[{i}].claim_id: unique string required')
  else: claim_ids.add(cid)
  if c.get('product_id')!=campaign.get('product_id'): errors.append(f'claims[{i}].product_id: must match campaign product_id')
  if not _nonempty(c.get('text')): errors.append(f'claims[{i}].text: non-empty required')
  if c.get('approved') is not True: errors.append(f'claims[{i}].approved: true required')
  approved=parse_dt(c.get('approved_at'),f'claims[{i}].approved_at',errors)
  if approved and as_of and approved>as_of: errors.append(f'claims[{i}].approved_at: future approval forbidden')
  if not _nonempty(c.get('approved_by')): errors.append(f'claims[{i}].approved_by: named approver required')
  if not isinstance(c.get('evidence_ids'),list) or not c.get('evidence_ids'): errors.append(f'claims[{i}].evidence_ids: non-empty array required')
 for i,e in enumerate(evidence):
  if not isinstance(e,dict): errors.append(f'evidence[{i}]: object required'); continue
  if set(e)-{'evidence_id','subject_type','subject_id','product_id','supports','value','content_digest','source_sha256','source_type','source_label','source_ref','url','captured_at','expires_at','synthetic'}: errors.append(f'evidence[{i}]: unknown fields')
  eid=e.get('evidence_id')
  if not _nonempty(eid) or eid in evidence_ids: errors.append(f'evidence[{i}].evidence_id: unique string required')
  else: evidence_ids.add(eid)
  for key in ('subject_type','subject_id','source_type','source_label','source_ref','content_digest','source_sha256'):
   if not _nonempty(e.get(key)): errors.append(f'evidence[{i}].{key}: non-empty required')
  if not re.fullmatch(r'[0-9a-f]{64}',str(e.get('content_digest',''))): errors.append(f'evidence[{i}].content_digest: sha256 hex required')
  if e.get('source_sha256') is not None and not re.fullmatch(r'[0-9a-f]{64}',str(e.get('source_sha256'))): errors.append(f'evidence[{i}].source_sha256: sha256 hex required')
  if 'value' not in e: errors.append(f'evidence[{i}].value: required')
  if not isinstance(e.get('supports'),list) or not e.get('supports'): errors.append(f'evidence[{i}].supports: non-empty array required')
  captured=parse_dt(e.get('captured_at'),f'evidence[{i}].captured_at',errors)
  if captured and as_of and captured>as_of: errors.append(f'evidence[{i}].captured_at: future evidence forbidden')
  if e.get('expires_at') is not None: parse_dt(e.get('expires_at'),f'evidence[{i}].expires_at',errors)
  if not isinstance(e.get('synthetic'),bool): errors.append(f'evidence[{i}].synthetic: boolean required')
 for i,c in enumerate(candidates):
  if not isinstance(c,dict): errors.append(f'candidates[{i}]: object required'); continue
  if set(c)-{'candidate_id','creator','proposal','signals','signal_evidence','budget_cap'}: errors.append(f'candidates[{i}]: unknown fields')
  cid=c.get('candidate_id')
  if not _nonempty(cid) or cid in candidate_ids: errors.append(f'candidates[{i}].candidate_id: unique string required')
  else: candidate_ids.add(cid)
  cr=c.get('creator') if isinstance(c.get('creator'),dict) else {}
  if set(cr)-{'stable_creator_id','platform','handle','follower_band','audience_segment'}: errors.append(f'candidates[{i}].creator: unknown fields')
  stable=cr.get('stable_creator_id')
  if not _nonempty(stable) or stable in creator_ids: errors.append(f'candidates[{i}].creator.stable_creator_id: unique stable ID required')
  else: creator_ids.add(stable)
  for key in ('platform','handle','follower_band','audience_segment'):
   if not _nonempty(cr.get(key)): errors.append(f'candidates[{i}].creator.{key}: required')
  pr=c.get('proposal') if isinstance(c.get('proposal'),dict) else {}
  if set(pr)-{'hook_id','hook_text','claim_id','draft_caption','commercial_relationship','disclosure_text'}: errors.append(f'candidates[{i}].proposal: unknown fields')
  for key in ('hook_id','hook_text','claim_id','draft_caption','commercial_relationship','disclosure_text'):
   if not _nonempty(pr.get(key)): errors.append(f'candidates[{i}].proposal.{key}: required')
  if pr.get('claim_id') not in claim_ids: errors.append(f'candidates[{i}].proposal.claim_id: unknown claim')
  if pr.get('commercial_relationship') not in {'gifted','paid','affiliate'}: errors.append(f'candidates[{i}].proposal.commercial_relationship: gifted/paid/affiliate required')
  sig=c.get('signals') if isinstance(c.get('signals'),dict) else {}
  if set(sig)-set(REQUIRED_SIGNALS): errors.append(f'candidates[{i}].signals: exact signal fields required')
  if not _number(sig.get('audience_fit'),0,1): errors.append(f'candidates[{i}].signals.audience_fit: 0..1 required')
  if not _number(sig.get('median_views'),0): errors.append(f'candidates[{i}].signals.median_views: nonnegative required')
  if not _number(sig.get('median_engagement_rate'),0,1): errors.append(f'candidates[{i}].signals.median_engagement_rate: 0..1 required')
  if not isinstance(sig.get('prior_experiments'),int) or sig.get('prior_experiments',-1)<0: errors.append(f'candidates[{i}].signals.prior_experiments: nonnegative integer required')
  links=c.get('signal_evidence') if isinstance(c.get('signal_evidence'),dict) else {}
  if set(links)-set(REQUIRED_SIGNALS): errors.append(f'candidates[{i}].signal_evidence: exact signal fields required')
  for field in REQUIRED_SIGNALS:
   if not isinstance(links.get(field),list) or not links.get(field) or not all(_nonempty(x) for x in links.get(field,[])): errors.append(f'candidates[{i}].signal_evidence.{field}: non-empty IDs required')
  if not isinstance(c.get('budget_cap'),int) or isinstance(c.get('budget_cap'),bool) or c.get('budget_cap',-1)<0: errors.append(f'candidates[{i}].budget_cap: nonnegative integer KRW required')
 for i,c in enumerate(claims):
  if isinstance(c,dict):
   for eid in c.get('evidence_ids',[]):
    if eid not in evidence_ids: errors.append(f'claims[{i}]: unknown evidence {eid}')
 for i,c in enumerate(candidates):
  if isinstance(c,dict):
   for ids in (c.get('signal_evidence') or {}).values():
    if isinstance(ids,list):
     for eid in ids:
      if eid not in evidence_ids: errors.append(f'candidates[{i}]: unknown evidence {eid}')
 if not errors:
  try:
   product_policy=trusted_product_policy(campaign['product_id'])
   if campaign['product_name']!=product_policy.get('product_name'): errors.append('campaign.product_name: does not match trusted product registry')
   if campaign['primary_metric'] not in product_policy.get('allowed_primary_metrics',[]): errors.append(f"campaign.primary_metric: exact trusted metric required; allowed={product_policy.get('allowed_primary_metrics',[])}")
   for i,claim in enumerate(claims):
    policy=(product_policy.get('approved_claims') or {}).get(claim.get('claim_id'))
    if not isinstance(policy,dict): errors.append(f'claims[{i}]: claim_id not present in trusted product registry'); continue
    for key in ('text','content_digest','approved','approved_at','approved_by'):
     actual=content_digest(claim.get('text')) if key=='content_digest' else claim.get(key)
     if actual!=policy.get(key): errors.append(f'claims[{i}].{key}: does not match trusted product registry')
  except ValidationError as exc: errors.extend(exc.errors)
 if errors: raise ValidationError(errors)
 return json.loads(json.dumps(raw,ensure_ascii=False))

def evidence_common(e:dict[str,Any],as_of:datetime,mode:str)->tuple[str,str|None]:
 captured=parse_dt(e['captured_at'],'captured_at')
 if captured and captured>as_of: return 'REJECTED_FUTURE','captured_at after decision as_of'
 if e.get('expires_at') and parse_dt(e['expires_at'],'expires_at')<as_of: return 'EXPIRED','evidence expired'
 if content_digest(e['value'])!=e['content_digest']: return 'CONTENT_DIGEST_MISMATCH','content_digest does not bind normalized value'
 if mode=='production' and (e.get('synthetic') or e.get('source_type')=='synthetic_demo'): return 'REJECTED_SYNTHETIC','synthetic evidence is demo-only'
 return ('SYNTHETIC_DEMO' if e.get('synthetic') else 'VERIFIED_SOURCE'),None

def claim_ledger(claim:dict[str,Any],campaign:dict[str,Any],evidence_by_id:dict[str,dict[str,Any]],as_of:datetime,mode:str,product_policy:dict[str,Any])->dict[str,Any]:
 rows=[]; ready=True; policy=(product_policy.get('approved_claims') or {}).get(claim['claim_id']) or {}
 approved_at=parse_dt(claim['approved_at'],'approved_at')
 trusted=(claim['product_id']==campaign['product_id'] and campaign['product_name']==product_policy.get('product_name') and claim.get('approved') is True and approved_at and approved_at<=as_of and claim.get('text')==policy.get('text') and content_digest(claim.get('text'))==policy.get('content_digest') and claim.get('approved_at')==policy.get('approved_at') and claim.get('approved_by')==policy.get('approved_by'))
 if not trusted: ready=False
 for eid in claim['evidence_ids']:
  e=evidence_by_id[eid]; status,reason=evidence_common(e,as_of,mode)
  exact=(e.get('subject_type')=='product_claim' and e.get('subject_id')==claim['claim_id'] and e.get('product_id')==campaign['product_id'] and 'claim.text' in e.get('supports',[]) and normalize_text(str(e.get('value','')))==normalize_text(str(policy.get('text',''))) and e.get('content_digest')==policy.get('content_digest'))
  url=e.get('url'); snapshot_path=None; snapshot=None
  official=(e.get('source_type')=='official_product_page' and _nonempty(url) and url==policy.get('source_url') and hostname_allowed(url,product_policy.get('official_domains') or []) and e.get('source_ref')==policy.get('snapshot_ref') and e.get('source_sha256')==policy.get('snapshot_sha256') and e.get('captured_at')==policy.get('snapshot_captured_at'))
  if not exact: status,reason='CLAIM_BINDING_MISMATCH','claim ID/product/value/digest differs from trusted registry'
  elif not official: status,reason='UNTRUSTED_CLAIM_SOURCE','trusted registry URL/domain/snapshot binding required'
  else:
   try:
    snapshot_path=resolve_path(e['source_ref'])
    if not snapshot_path.is_file() or file_sha256(snapshot_path)!=policy.get('snapshot_sha256'): status,reason='TRUSTED_SNAPSHOT_SHA256_MISMATCH','bundled/access-controlled snapshot digest mismatch'
    else:
     snapshot=json.loads(snapshot_path.read_text(encoding='utf-8')); snap_claim=(snapshot.get('approved_claims') or {}).get(claim['claim_id'])
     if snapshot.get('product_id')!=campaign['product_id'] or snapshot.get('product_name')!=campaign['product_name'] or snapshot.get('source_url')!=url or snapshot.get('captured_at')!=e.get('captured_at') or normalize_text(str(snap_claim or ''))!=normalize_text(str(policy.get('text',''))): status,reason='TRUSTED_SNAPSHOT_CONTENT_MISMATCH','snapshot product/URL/claim/time differs from trusted registry'
   except (OSError,json.JSONDecodeError,ValueError) as exc: status,reason='TRUSTED_SNAPSHOT_INVALID',str(exc)
  if status not in {'VERIFIED_SOURCE','SYNTHETIC_DEMO'}: ready=False
  rows.append({'evidence_id':eid,'status':status,'reason':reason,'content_digest':e['content_digest'],'source_ref':e['source_ref'],'source_sha256':e.get('source_sha256'),'source_label':e['source_label'],'trusted_registry_path':trusted_registry_display_path()})
 return {'claim_id':claim['claim_id'],'product_id':claim['product_id'],'normalized_claim_text':normalize_text(claim['text']),'approved_at':claim['approved_at'],'approved_by':claim['approved_by'],'trusted_policy_match':bool(trusted),'sources':rows,'ready':ready}

def creator_ledger(candidate:dict[str,Any],campaign:dict[str,Any],evidence_by_id:dict[str,dict[str,Any]],as_of:datetime,mode:str)->tuple[list[dict[str,Any]],list[str]]:
 roots=[resolve_path(x) for x in campaign['allowed_input_roots']]; rows=[]; failures=[]; stable=candidate['creator']['stable_creator_id']
 for field in REQUIRED_SIGNALS:
  sources=[]; valid=False
  for eid in candidate['signal_evidence'][field]:
   e=evidence_by_id[eid]; status,reason=evidence_common(e,as_of,mode); path=None; record=None
   exact=(e.get('subject_type')=='creator' and e.get('subject_id')==stable and f'signals.{field}' in e.get('supports',[]) and normalize_value(e.get('value'))==normalize_value(candidate['signals'][field]))
   if not exact: status,reason='CREATOR_BINDING_MISMATCH','stable creator/field/value mismatch'
   try:
    path=resolve_path(e['source_ref'])
    if not within(path,roots): status,reason='SOURCE_PATH_FORBIDDEN','source_ref outside allowed_input_roots'
    elif not path.is_file(): status,reason='SOURCE_FILE_MISSING','source_ref file missing'
    elif not e.get('source_sha256') or file_sha256(path)!=e['source_sha256']: status,reason='SOURCE_SHA256_MISMATCH','actual source file digest mismatch'
    else:
     record=json.loads(path.read_text(encoding='utf-8'))
     rec_time=parse_dt(record.get('captured_at'),'record.captured_at')
     if record.get('stable_creator_id')!=stable or normalize_value((record.get('signals') or {}).get(field))!=normalize_value(e.get('value')): status,reason='SOURCE_CONTENT_MISMATCH','source file creator/field/value mismatch'
     elif not rec_time or rec_time>as_of or normalize_text(record.get('captured_at',''))!=normalize_text(e['captured_at']): status,reason='SOURCE_TIME_MISMATCH','source captured_at is future or inconsistent'
   except (OSError,json.JSONDecodeError,ValueError) as exc: status,reason='SOURCE_FILE_INVALID',str(exc)
   allowed=(mode=='demo' and e.get('source_type')=='synthetic_demo') or e.get('source_type') in PRODUCTION_SIGNAL_SOURCES[field]
   if status in {'VERIFIED_SOURCE','SYNTHETIC_DEMO'} and exact and allowed: valid=True
   elif status in {'VERIFIED_SOURCE','SYNTHETIC_DEMO'} and not allowed: status,reason='SOURCE_TYPE_MISMATCH',f'{e.get("source_type")} not admissible for {field}'
   sources.append({'evidence_id':eid,'status':status,'reason':reason,'source_ref':e['source_ref'],'source_sha256':e.get('source_sha256'),'content_digest':e['content_digest'],'captured_at':e['captured_at']})
  if not valid: failures.append(f'MISSING_VALID_EVIDENCE:{field}')
  rows.append({'field':f'signals.{field}','reported_value':candidate['signals'][field],'sources':sources,'ready':valid})
 return rows,failures

def compliance(candidate:dict[str,Any],claim:dict[str,Any])->list[str]:
 p=candidate['proposal']; policy=json.loads(POLICY_PATH.read_text()); fail=[]
 if not claim['ready']: fail.append('UNAPPROVED_OR_UNSUPPORTED_PRODUCT_CLAIM')
 limit=policy['disclosure']['must_appear_within_first_characters']; prefix=p['draft_caption'].strip()[:limit]; disclosure=p['disclosure_text'].strip()
 if not any(m in disclosure[:limit] for m in policy['disclosure']['accepted_markers']) or disclosure not in prefix: fail.append('MISSING_PROMINENT_ECONOMIC_RELATIONSHIP_DISCLOSURE')
 combined=f"{p['hook_text']} {p['draft_caption']}"
 if re.search(r'(광고|협찬|제품\s*제공).{0,10}(아님|아니|아닙니다)|제품(을|를)?\s*제공.{0,15}(않|안\s|아니|없|못)|내돈내산',combined,re.I): fail.append('NEGATED_OR_CONTRADICTORY_DISCLOSURE')
 for rule in policy['blocked_expressions']:
  if re.search(rule['pattern'],combined,re.I): fail.append('BLOCKED_EXPRESSION:'+rule['code'])
 return sorted(set(fail))

def priority(candidate:dict[str,Any],campaign:dict[str,Any],prior_learning:dict[str,Any]|None=None)->dict[str,Any]:
 s=candidate['signals']; n=campaign['normalization']; w=campaign['priority_weights']
 delivery=(min(s['median_views']/n['median_views_target'],1)+min(s['median_engagement_rate']/n['engagement_rate_target'],1))/2
 prior_count=min(max(int((prior_learning or {}).get('outcome_count',0)),0),5); effective_prior=s['prior_experiments']+prior_count
 learn=1/(1+effective_prior); score=w['audience_fit']*s['audience_fit']+w['delivery_signal']*delivery+w['learning_priority']*learn
 return {'name':'decision_priority_not_incrementality','score':round(score,9),'components':{'audience_fit':s['audience_fit'],'delivery_signal':round(delivery,9),'learning_priority':round(learn,9)},'weights':w,'formula':'audience_fit*w + mean(capped_views_ratio,capped_engagement_ratio)*w + 1/(1+creator_prior_experiments+capped_product_outcomes)*w','prior_learning_adjustment':{'product_outcomes_used':prior_count,'creator_prior_experiments':s['prior_experiments'],'effective_prior_experiments':effective_prior,'cap':5},'causal_claim':False}

def canonical_seed(campaign:dict[str,Any],eligible:list[dict[str,Any]],randomization_context:dict[str,str],namespace_id:str)->str:
 material={'seed_protocol':'seedledger-commit-reveal-v3','server_campaign_id':randomization_context['server_campaign_id'],'server_entropy':randomization_context['server_entropy'],'randomization_namespace_id':namespace_id,'product_id':campaign['product_id'],'primary_metric':campaign['primary_metric'],'stable_creator_ids':sorted(x['stable_creator_id'] for x in eligible)}
 return digest(material)
def randomized_arm_counts(unit_count:int,holdout:float)->tuple[int,int]:
 if unit_count<2: return 0,max(unit_count,0)
 controls=max(1,round(unit_count*holdout)); controls=min(controls,unit_count-1)
 return unit_count-controls,controls
def assign(eligible:list[dict[str,Any]],seed:str,holdout:float)->dict[str,str]:
 ordered=sorted(eligible,key=lambda x:(digest(seed+'|'+x['stable_creator_id']),x['stable_creator_id']))
 _,controls=randomized_arm_counts(len(ordered),holdout)
 return {x['stable_creator_id']:('WAITLIST_CONTROL' if i<controls else 'SEED_NOW') for i,x in enumerate(ordered)}

def preflight_randomization_feasibility(eligible:list[dict[str,Any]],campaign:dict[str,Any])->dict[str,Any]:
 """Prove every possible treatment subset can absorb the integer KRW budget."""
 treatment_count,control_count=randomized_arm_counts(len(eligible),campaign['holdout_fraction'])
 total=int(campaign['total_budget']); minimum=int(campaign['minimum_cell_budget']); global_cap=int(total*campaign['max_creator_share'])
 effective_caps=sorted(min(int(x['budget_cap']),global_cap) for x in eligible)
 worst_subset=effective_caps[:treatment_count] if treatment_count else []
 reasons=[]
 if treatment_count<1: reasons.append('PREFLIGHT_NO_TREATMENT_UNITS')
 if any(cap<minimum for cap in effective_caps): reasons.append('PREFLIGHT_POSSIBLE_TREATMENT_CAP_BELOW_MINIMUM_CELL')
 if total<minimum*treatment_count: reasons.append('PREFLIGHT_TOTAL_BUDGET_BELOW_TREATMENT_MINIMUMS')
 if sum(worst_subset)<total: reasons.append('PREFLIGHT_WORST_CASE_TREATMENT_CAPS_CANNOT_ABSORB_TOTAL_BUDGET')
 return {'status':'STOP_INFEASIBLE_NO_COMMIT' if reasons else 'READY_FOR_COMMIT','reasons':reasons,'eligible_units':len(eligible),'possible_treatment_units':treatment_count,'possible_control_units':control_count,'minimum_cell_budget':minimum,'global_max_creator_share_cap':global_cap,'lowest_effective_caps_for_possible_treatment':worst_subset,'lowest_effective_caps_sum':sum(worst_subset),'total_budget':total,'all_possible_treatment_subsets_feasible':not reasons}

def allocate_largest_remainder(treatment:list[dict[str,Any]],total:int,minimum:int,max_share:float)->tuple[str,dict[str,int],list[str]]:
 ids=[x['stable_creator_id'] for x in treatment]; global_cap=int(total*max_share); caps={x['stable_creator_id']:min(int(x['budget_cap']),global_cap) for x in treatment}
 reasons=[]
 if not treatment: reasons.append('NO_TREATMENT_UNITS')
 if any(caps[x]<minimum for x in ids): reasons.append('CREATOR_CAP_BELOW_MINIMUM_CELL')
 if total<minimum*len(ids): reasons.append('TOTAL_BUDGET_BELOW_MINIMUM_CELLS')
 if sum(caps.values())<total: reasons.append('CREATOR_CAPS_CANNOT_ABSORB_TOTAL_BUDGET')
 if reasons: return 'STOP_INFEASIBLE',{x:0 for x in ids},reasons
 allocation={x:minimum for x in ids}; remaining=total-minimum*len(ids); score={x['stable_creator_id']:max(x['priority']['score'],0) for x in treatment}
 active={x for x in ids if allocation[x]<caps[x]}
 while remaining>0 and active:
  active_ids=sorted(active); denom=math.fsum(score[x] for x in active_ids)
  weights={x:(score[x]/denom if denom else 1/len(active_ids)) for x in active_ids}
  ideals={x:remaining*weights[x] for x in active_ids}
  base={x:min(caps[x]-allocation[x],math.floor(ideals[x])) for x in active_ids}
  used=sum(base.values())
  for x,n in base.items(): allocation[x]+=n
  remaining-=used; active={x for x in active if allocation[x]<caps[x]}
  if remaining<=0 or not active: break
  order=sorted(active,key=lambda x:(-(ideals.get(x,0)-math.floor(ideals.get(x,0))),x))
  progressed=0
  for x in order:
   if remaining<=0: break
   if allocation[x]<caps[x]: allocation[x]+=1; remaining-=1; progressed+=1
  active={x for x in active if allocation[x]<caps[x]}
  if used==0 and progressed==0: break
 if remaining: return 'STOP_INFEASIBLE',{x:0 for x in ids},['ALLOCATION_REMAINDER_UNRESOLVED']
 return 'READY',allocation,[]

def sample_size(exp:dict[str,Any])->int:
 p1=exp['baseline_event_rate']; p2=p1+exp['minimum_detectable_lift_absolute']; p=(p1+p2)/2
 z1=NormalDist().inv_cdf(1-exp['alpha']/2); z2=NormalDist().inv_cdf(exp['power'])
 return math.ceil(2*p*(1-p)*(z1+z2)**2/(p2-p1)**2)

def run_decision(raw:Any,prior_learning:dict[str,Any]|None=None,randomization_context:dict[str,str]|None=None,reveal_assignments:bool|None=None)->dict[str,Any]:
 p=validate_input(raw); as_of=parse_dt(p['as_of'],'as_of'); c=p['campaign']; e_by={x['evidence_id']:x for x in p['evidence']}; cl_by={x['claim_id']:x for x in p['claims']}; product_policy=trusted_product_policy(c['product_id'])
 semantic_hash=portfolio_fingerprint(p); caller_hash=digest(p); client_campaign_id=c['campaign_id']; namespace=randomization_namespace(p); namespace_id=namespace['randomization_namespace_id']
 if randomization_context is None and p['mode']=='demo':
  randomization_context={'server_campaign_id':'demo_campaign_'+semantic_hash[:16],'server_entropy':digest({'demo_only':semantic_hash}),'commitment_id':'DEMO_ONLY','entropy_commit':'DEMO_ONLY'}
 if reveal_assignments is None: reveal_assignments=p['mode']=='demo' or randomization_context is not None
 if reveal_assignments and (not isinstance(randomization_context,dict) or not _nonempty(randomization_context.get('server_campaign_id')) or not _nonempty(randomization_context.get('server_entropy'))): raise ValidationError(['COMMITTED_RANDOMIZATION_CONTEXT_REQUIRED'])
 if randomization_context and randomization_context.get('randomization_namespace_id') not in {None,namespace_id}: raise ValidationError(['RANDOMIZATION_CONTEXT_NAMESPACE_MISMATCH'])
 server_campaign_id=randomization_context.get('server_campaign_id') if randomization_context else None
 decision_material={'portfolio_fingerprint':semantic_hash,'server_campaign_id':server_campaign_id or 'PREVIEW'}
 decision_id=('decision_' if reveal_assignments else 'preview_')+digest(decision_material)[:16]
 claim_ledgers={k:claim_ledger(v,c,e_by,as_of,p['mode'],product_policy) for k,v in cl_by.items()}; results=[]; eligible=[]; learning=prior_learning or {'status':'NO_PRIOR_OUTCOMES','outcome_count':0}
 for cand in p['candidates']:
  ledger,ef=creator_ledger(cand,c,e_by,as_of,p['mode']); cf=compliance(cand,claim_ledgers[cand['proposal']['claim_id']]); gate='BLOCK_COMPLIANCE' if cf else ('HOLD_EVIDENCE' if ef else 'ELIGIBLE')
  row={'candidate_id':cand['candidate_id'],'stable_creator_id':cand['creator']['stable_creator_id'],'creator':cand['creator'],'hook_id':cand['proposal']['hook_id'],'claim_id':cand['proposal']['claim_id'],'gate':gate,'gate_executed_before_priority':True,'compliance_failures':cf,'evidence_failures':ef,'evidence_ledger':ledger,'claim_ledger':claim_ledgers[cand['proposal']['claim_id']],'budget_cap':cand['budget_cap'],'priority':None,'assignment':'NOT_ASSIGNED','allocated_budget':0}
  if gate=='ELIGIBLE': row['priority']=priority(cand,c,learning); eligible.append(row)
  results.append(row)
 stop=[]
 if len(eligible)<2: stop.append('AT_LEAST_TWO_ELIGIBLE_UNITS_REQUIRED')
 if len(eligible)>c['experiment']['max_randomized_units']: stop.append('ELIGIBLE_UNITS_EXCEED_MAX_RANDOMIZED_UNITS')
 preflight=preflight_randomization_feasibility(eligible,c) if not stop else {'status':'STOP_INFEASIBLE_NO_COMMIT','reasons':list(stop),'eligible_units':len(eligible),'all_possible_treatment_subsets_feasible':False}
 stop.extend(x for x in preflight['reasons'] if x not in stop)
 plan=None; allocation={}; allocation_reasons=[]; post_commit_infeasible=False
 if stop: portfolio_status='STOP_INFEASIBLE'
 elif not reveal_assignments:
  portfolio_status='PREVIEW_COMMIT_REQUIRED'
  for row in eligible: row['assignment']='HIDDEN_UNTIL_APPEND_ONLY_COMMIT'
 else:
  seed=canonical_seed(c,eligible,randomization_context,namespace_id); assignments=assign(eligible,seed,c['holdout_fraction']); treatment=[x for x in eligible if assignments[x['stable_creator_id']]=='SEED_NOW']
  portfolio_status,allocation,allocation_reasons=allocate_largest_remainder(treatment,int(c['total_budget']),int(c['minimum_cell_budget']),c['max_creator_share'])
  if portfolio_status=='READY':
   for row in eligible: row['assignment']=assignments[row['stable_creator_id']]; row['allocated_budget']=allocation.get(row['stable_creator_id'],0)
   n=sample_size(c['experiment']); nt=sum(v=='SEED_NOW' for v in assignments.values()); nc=sum(v=='WAITLIST_CONTROL' for v in assignments.values()); powered=min(nt,nc)>=n
   experiment_id='experiment_'+digest({'decision_id':decision_id,'assignments':assignments,'seed':seed})[:16]; window_end=(as_of+timedelta(days=c['attribution_window_days'])).isoformat()
   plan={'experiment_id':experiment_id,'design':'prospective_randomized_waitlist_control','canonical_seed_digest':seed,'assignment':assignments,'randomization_unit':'stable_creator_id','treatment':'seed now with approved brief','control':'delayed-start waitlist','primary_metric':c['primary_metric'],'estimand':f"ITT difference in {c['primary_metric']} event rate",'attribution_window_days':c['attribution_window_days'],'window_start':p['as_of'],'window_end':window_end,'alpha':c['experiment']['alpha'],'power':c['experiment']['power'],'required_units_per_arm_approximation':n,'available_treatment_units':nt,'available_control_units':nc,'power_status':'POWERED' if powered else 'PILOT_ONLY_INSUFFICIENT_POWER','claim_policy':'PREREGISTERED_ANALYSIS_ALLOWED' if powered else 'PILOT_ONLY_DO_NOT_CLAIM','precommitted_exclusions':['duplicate stable_creator_id','pre-randomization opt-out'],'do_not_adjust_for':['post-treatment views','post-treatment engagement','attributed dashboard conversions']}
  else: stop.extend(allocation_reasons); post_commit_infeasible=True
 if portfolio_status=='STOP_INFEASIBLE':
  for row in eligible: row['assignment']='NOT_ASSIGNED_STOP_INFEASIBLE'; row['allocated_budget']=0
 if portfolio_status=='PREVIEW_COMMIT_REQUIRED': outcome_status='NO_ASSIGNMENT_REVEALED_BEFORE_COMMIT'
 else: outcome_status='NO_CAUSAL_RESULT_BEFORE_FINAL_BOUND_OUTCOME' if plan and plan['power_status']=='POWERED' else ('PILOT_ONLY_DO_NOT_CLAIM' if plan else 'STOP_INFEASIBLE_NO_EXPERIMENT')
 if portfolio_status=='STOP_INFEASIBLE' and not post_commit_infeasible:
  proof={'status':'PREFLIGHT_STOP_NO_COMMIT','randomization_namespace':namespace,'caller_campaign_id_excluded_from_seed':True,'presentation_only_metadata_excluded_from_fingerprint':True,'assignment_revealed':False}
 elif not reveal_assignments:
  proof={'status':'COMMIT_REQUIRED','randomization_namespace':namespace,'caller_campaign_id_excluded_from_seed':True,'presentation_only_metadata_excluded_from_fingerprint':True,'assignment_revealed':False}
 else:
  proof={'status':'POST_COMMIT_INFEASIBLE_LOCKED' if post_commit_infeasible else ('COMMITTED_AND_REVEALED' if p['mode']=='production' else 'DEMO_ONLY_REVEAL'),'commitment_id':randomization_context.get('commitment_id'),'server_campaign_id':server_campaign_id,'entropy_commit':randomization_context.get('entropy_commit'),'entropy_reveal':randomization_context.get('server_entropy'),'randomization_namespace':namespace,'caller_campaign_id_excluded_from_seed':True,'presentation_only_metadata_excluded_from_fingerprint':True,'assignment_revealed':not post_commit_infeasible}
 ranked=sorted(results,key=lambda x:(x['gate']!='ELIGIBLE',-(x['priority'] or {}).get('score',-1),x['stable_creator_id']))
 registry=load_trusted_registry()
 return {'schema_version':'2.0','engine_version':'3.0.0','decision_id':decision_id,'input_digest':semantic_hash,'caller_input_digest':caller_hash,'as_of':p['as_of'],'mode':p['mode'],'campaign_id':server_campaign_id,'client_campaign_id':client_campaign_id,'product_id':c['product_id'],'portfolio_status':portfolio_status,'stop_reasons':stop,'randomization_preflight':preflight,'prior_learning':learning,'randomization_proof':proof,'trusted_policy':{'registry_version':registry['registry_version'],'registry_digest':digest(registry),'registry_path':trusted_registry_display_path(),'product_id':c['product_id'],'allowed_primary_metrics':product_policy['allowed_primary_metrics'],'caller_cannot_override':True},'decision_contract':{'trusted_product_registry_claim_snapshot_binding':True,'trusted_canonical_primary_metric':True,'creator_file_path_sha_field_binding':True,'commit_before_assignment_reveal':True,'preflight_all_treatment_subsets_before_commit':True,'caller_campaign_id_excluded_from_seed':True,'presentation_only_metadata_excluded_from_fingerprint':True,'active_namespace_single_entropy_commit':True,'new_experiment_requires_final_outcome_and_later_window':True,'server_receipt_clock_bounds_outcome_window':True,'simultaneous_largest_remainder_allocation':True,'prior_outcomes_modify_learning_priority':True,'underpowered_never_claims':True,'append_only_memory_required_for_outcomes':True},'summary':{'candidate_count':len(results),'eligible_count':len(eligible),'blocked_compliance_count':sum(x['gate']=='BLOCK_COMPLIANCE' for x in results),'held_evidence_count':sum(x['gate']=='HOLD_EVIDENCE' for x in results),'allocated_budget':sum(allocation.values()) if portfolio_status=='READY' else 0,'unallocated_budget':0 if portfolio_status=='READY' else c['total_budget'],'currency':c['currency']},'candidates':ranked,'experiment_plan':plan,'outcome_claim_status':outcome_status}

def validate_outcome(raw:Any)->dict[str,Any]:
 errors=[]
 if not isinstance(raw,dict): raise ValidationError(['$: object required'])
 allowed={'decision_id','experiment_id','measured_at','metric_name','measurement_source_uri','measurement_source_sha256','final','arms'}
 if set(raw)-allowed: errors.append(f'$: unknown fields {sorted(set(raw)-allowed)}')
 for k in ('decision_id','experiment_id','measured_at','metric_name','measurement_source_uri','measurement_source_sha256'):
  if not _nonempty(raw.get(k)): errors.append(f'{k}: required')
 if raw.get('final') is not True: errors.append('final: true required')
 parse_dt(raw.get('measured_at'),'measured_at',errors)
 if not re.fullmatch(r'[0-9a-f]{64}',str(raw.get('measurement_source_sha256',''))): errors.append('measurement_source_sha256: sha256 required')
 arms=raw.get('arms')
 if not isinstance(arms,dict) or set(arms)!={'treatment','control'}: errors.append('arms: exact treatment/control required')
 else:
  for name,arm in arms.items():
   if not isinstance(arm,dict): errors.append(f'arms.{name}: object required'); continue
   if set(arm)!={'unit_ids','events'}: errors.append(f'arms.{name}: exact unit_ids/events required')
   ids=arm.get('unit_ids')
   if not isinstance(ids,list) or not ids or not all(_nonempty(x) for x in ids) or len(ids)!=len(set(ids)): errors.append(f'arms.{name}.unit_ids: unique non-empty IDs required')
   if not isinstance(arm.get('events'),int) or arm.get('events',-1)<0 or arm.get('events',0)>len(ids or []): errors.append(f'arms.{name}.events: integer 0..len(unit_ids) required')
  if isinstance(arms.get('treatment'),dict) and isinstance(arms.get('control'),dict) and set(arms['treatment'].get('unit_ids') or []) & set(arms['control'].get('unit_ids') or []): errors.append('arms: treatment/control unit_ids must be disjoint')
 if errors: raise ValidationError(errors)
 return json.loads(json.dumps(raw,ensure_ascii=False))

def wilson(events:int,n:int,z:float=1.959963984540054)->tuple[float,float]:
 p=events/n; d=1+z*z/n; center=(p+z*z/(2*n))/d; half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
 return max(0,center-half),min(1,center+half)
def fisher_two_sided(a:int,b:int,c:int,d:int)->float:
 row1=a+b; row2=c+d; col1=a+c; total=row1+row2
 lo=max(0,col1-row2); hi=min(row1,col1)
 def prob(x:int)->float: return math.comb(row1,x)*math.comb(row2,col1-x)/math.comb(total,col1)
 observed=prob(a); return min(1.0,sum(prob(x) for x in range(lo,hi+1) if prob(x)<=observed+1e-15))

def analyze_outcome(raw:Any,plan:dict[str,Any]|None=None)->dict[str,Any]:
 o=validate_outcome(raw); t=o['arms']['treatment']; c=o['arms']['control']; nt=len(t['unit_ids']); nc=len(c['unit_ids']); pt=t['events']/nt; pc=c['events']/nc; diff=pt-pc
 tl,tu=wilson(t['events'],nt); cl,cu=wilson(c['events'],nc); interval=(tl-cu,tu-cl)
 pooled=(t['events']+c['events'])/(nt+nc); expected=[nt*pooled,nt*(1-pooled),nc*pooled,nc*(1-pooled)]
 if min(expected)<5:
  method='fisher_exact_two_sided'; pvalue=fisher_two_sided(t['events'],nt-t['events'],c['events'],nc-c['events'])
 else:
  method='two_proportion_z'; se=math.sqrt(pooled*(1-pooled)*(1/nt+1/nc)); z=diff/se if se else 0; pvalue=2*(1-NormalDist().cdf(abs(z))) if se else 1
 if plan is None: interpretation='UNBOUND_ANALYSIS_DO_NOT_CLAIM'; allowed=False
 elif plan.get('power_status')!='POWERED': interpretation='PILOT_ONLY_DO_NOT_CLAIM'; allowed=False
 elif pvalue<plan.get('alpha',.05) and interval[0]>0: interpretation='PREREGISTERED_DIFFERENCE_WITH_ASSUMPTION_REVIEW'; allowed=True
 else: interpretation='INCONCLUSIVE_DO_NOT_CLAIM'; allowed=False
 return {'decision_id':o['decision_id'],'experiment_id':o['experiment_id'],'metric_name':o['metric_name'],'final':True,'treatment_rate':round(pt,9),'control_rate':round(pc,9),'absolute_difference':round(diff,9),'difference_interval_95_newcombe':[round(interval[0],9),round(interval[1],9)],'test_method':method,'p_value':round(pvalue,12),'bound_power_status':plan.get('power_status') if plan else None,'interpretation':interpretation,'causal_claim_allowed':allowed,'measurement_provenance':{'source_uri':o['measurement_source_uri'],'source_sha256':o['measurement_source_sha256'],'measured_at':o['measured_at'],'integrity_binding_verified':plan is not None,'source_authenticity_verified':False},'limitations':['SHA-256 proves bound file integrity, not publisher/source authenticity','Wilson/Newcombe conservative interval','assignment integrity required','interference not automatically corrected']}

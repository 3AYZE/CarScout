"""Free offline MSRP references, imported from explicit public data downloads.
No search-engine scraping, API keys, or per-listing network calls.
"""
from __future__ import annotations
import csv, io, json, re, threading, time
from collections import defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import urlparse
import requests
from . import store
from .vehicle_identity import normalize_model_trim, is_known_discontinued, reference_variant_compatible

CSV_URL = 'https://trimslate.com/data/export'
CSV_CREDIT = 'Trimslate (https://trimslate.com/data), CC BY 4.0 attribution'
REPO = 'https://raw.githubusercontent.com/nadeaujonny/car-catalog/main/'
REPO_CREDIT = 'Car Catalog by Jonathan Nadeau (MIT), https://github.com/nadeaujonny/car-catalog'
MAX_BYTES = 64 * 1024 * 1024
SEED_DIR = Path(__file__).parent / "catalog_seed"
_SEED = None
_LOCK = threading.RLock()
_WRITE_LOCK = threading.Lock()
_INDEX = None
_PATH = None

def key(s):
    return re.sub(r'[^a-z0-9]', '', str(s or '').casefold())

def drive(s):
    k=key(s)
    return {'frontwheeldrive':'fwd','rearwheeldrive':'rwd','allwheeldrive':'awd','fourwheeldrive':'4wd','4x4':'4wd','2wd':'','4wheeldrive':'4wd','allwheel':'awd','shawd':'awd','quattro':'awd','4motion':'awd','4matic':'awd','sawc':'awd'}.get(k,k if k in ('fwd','rwd','awd','4wd') else '')

def price(s):
    try:
        n=float(str(s).replace('$','').replace(',','').strip())
        return int(n) if n.is_integer() and 1000 <= n <= 10000000 else None
    except (ValueError, TypeError, OverflowError): return None

def fuel_kind(s):
    k=key(s)
    if k in {'ice','gas','gasoline','petrol','diesel','internalcombustion','internalcombustionengine'}: return 'ice'
    if k in {'ev','bev','electric','batteryelectric','batteryelectricvehicle'}: return 'ev'
    if k in {'phev','pluginhybrid','pluginhybridelectric','pluginhybridelectricvehicle'}: return 'phev'
    if k in {'hev','hybrid','hybridelectric','hybridelectricvehicle','mhev','mildhybrid'}: return 'hybrid'
    return ''

def variant(text):
    k=key(text)
    if 'plugin' in k or 'phev' in k or '4xe' in k: return 'phev'
    if 'hybrid' in k or 'hev' in k: return 'hybrid'
    if 'electric' in k or 'mache' in k or 'etron' in k or re.search(r'\bev\b',str(text),re.I): return 'ev'
    return ''

def configuration_fuel(model, trim, engine=''):
    named = variant(str(model or '')+' '+str(trim or '')+' '+str(engine or ''))
    if named: return named
    explicit = fuel_kind(engine)
    if explicit: return explicit
    if re.search(r'\b(?:gasoline|diesel|gas|petrol)\b', str(engine or ''), re.I): return 'ice'
    return ''

def trim_drive(s):
    m=re.search(r'\b(AWD|FWD|RWD|4WD|4x4|quattro|SH-AWD|4MOTION|4MATIC|S-AWC)\s*$',str(s),re.I)
    return drive(m.group(1)) if m else ''

def record(year, make, model, trim, drivetrain, amount, source, url, fuel=''):
    try: y=int(year)
    except (ValueError, TypeError): return None
    if not 1980 <= y <= date.today().year+2 or not price(amount) or not make or not model: return None
    make,model,trim=normalize_model_trim(str(make),str(model),str(trim or ''))
    if not key(make) or not key(model) or key(model)=='unknown': return None
    try:
        parsed=urlparse(str(url))
        if parsed.scheme not in ('https','http') or not parsed.hostname: return None
    except ValueError: return None
    d=drive(drivetrain); td=trim_drive(trim)
    if d and td and d!=td: return None
    named=variant(model+' '+trim); explicit=fuel_kind(fuel)
    if named and explicit and named!=explicit: return None
    return [y,make,model,trim,d or td,price(amount),str(source),str(url),explicit or named]

def csv_import_report(data):
    """Explain missing MSRP coverage without treating missing values as zero prices."""
    reader=csv.DictReader(io.StringIO(data.decode('utf-8-sig')))
    needed={'year','make','model','trim','msrp'}
    if not needed.issubset(set(reader.fieldnames or [])): raise ValueError('Missing expected MSRP CSV columns')
    out=[]
    counts={'total':0,'missing_msrp':0,'invalid_msrp':0,'unconfirmed_msrp':0,'invalid_configuration':0,'usable':0}
    for r in reader:
        counts['total']+=1
        if not str(r.get('msrp') or '').strip(): counts['missing_msrp']+=1; continue
        if not price(r['msrp']): counts['invalid_msrp']+=1; continue
        if str(r.get('confirmed','')).strip().lower() in {'false','0','no','unconfirmed'}: counts['unconfirmed_msrp']+=1; continue
        x=record(r['year'],r['make'],r['model'],r['trim'],r.get('drivetrain'),r['msrp'],CSV_CREDIT,'https://trimslate.com/data',r.get('powertrain') or r.get('fuel_type'))
        if x: out.append(x); counts['usable']+=1
        else: counts['invalid_configuration']+=1
    return out,counts

def parse_csv(data):
    out,counts=csv_import_report(data)
    if not out:
        raise ValueError(f"Dataset has no usable MSRP rows ({counts['total']} total; {counts['missing_msrp']} missing MSRP; {counts['unconfirmed_msrp']} unconfirmed; {counts['invalid_msrp']} invalid MSRP; {counts['invalid_configuration']} invalid configurations); old catalog retained")
    return out

def parse_brand(data):
    obj=json.loads(data)
    if not isinstance(obj,dict) or not isinstance(obj.get('models'),list) or not obj.get('brand'): raise ValueError('Unexpected brand schema')
    out=[]
    for m in obj['models']:
        if not isinstance(m,dict): continue
        trims=m.get('trims')
        if not isinstance(trims,list): continue
        for t in trims:
            if not isinstance(t,dict): continue
            sources=t.get('sources')
            if not isinstance(sources,dict): continue
            src=sources.get('msrp_base')
            if isinstance(src,dict): src=src.get('url') or src.get('source')
            if not isinstance(src,str): continue
            pt=t.get('powertrain') or {}
            if not isinstance(pt,dict): pt={}
            x=record(m.get('model_year'),obj['brand'],m.get('model'),t.get('trim'),pt.get('drivetrain'),t.get('msrp_base'),REPO_CREDIT,src,pt.get('type'))
            if x: out.append(x)
    return out

def _path(): return Path(store.DB).parent/'bulk_catalog.json'

def _load():
    p=_path()
    try:
        if p.stat().st_size>MAX_BYTES: raise ValueError('Catalog file too large')
        obj=json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(obj,dict): return {}
        groups={}
        for name, group in obj.items():
            if not isinstance(group,dict) or not isinstance(group.get('rows'),list): continue
            rows=_validated_rows(group['rows'])
            if rows:
                updated=group.get('updated',0)
                groups[name]={'updated':updated if isinstance(updated,(int,float)) else 0,'rows':rows}
        return groups
    except (OSError,ValueError): return {}

def _seed():
    global _SEED
    if _SEED is None:
        groups={}
        for p in sorted(SEED_DIR.glob('*.json')):
            try:
                rows=parse_brand(p.read_bytes())
                if rows: groups['Car Catalog / '+p.stem]={'updated':0,'rows':rows}
            except (OSError,ValueError,TypeError): continue
        _SEED=groups
    return _SEED

def _combined(groups):
    return {**_seed(), **groups}

def _build(sources):
    idx=defaultdict(lambda:defaultdict(list))
    for group in sources.values():
        if not isinstance(group,dict): continue
        for r in group.get('rows',[]):
            if isinstance(r,list) and len(r) in (8,9) and isinstance(r[0],int) and price(r[5]):
                if len(r)==8: r=r+[variant(str(r[2])+' '+str(r[3]))]
                if not r[4] and trim_drive(r[3]): r=r[:4]+[trim_drive(r[3])]+r[5:]
                idx[(key(r[1]),key(r[2]))][r[0]].append(r)
    return idx

def index():
    global _INDEX,_PATH
    with _LOCK:
        if _INDEX is None or _PATH!=_path():
            _INDEX=_build(_combined(_load())); _PATH=_path()
        return _INDEX

def _validated_rows(rows):
    valid=[]
    for r in rows:
        if not isinstance(r,(list,tuple)) or len(r) not in (8,9): continue
        try: checked=record(*r[:8], fuel=r[8] if len(r)==9 else '')
        except (TypeError,ValueError,AttributeError): continue
        if checked: valid.append(checked)
    return valid

def replace_source(name, rows):
    global _INDEX,_PATH
    rows=_validated_rows(rows)
    if not rows: raise ValueError('Empty or invalid pricing source; previous data retained')
    with _WRITE_LOCK:
        groups=_load(); groups[name]={'updated':time.time(),'rows':list({tuple(r):r for r in rows}.values())}
        p=_path(); p.parent.mkdir(parents=True,exist_ok=True); tmp=p.with_suffix('.tmp')
        tmp.write_text(json.dumps(groups,separators=(',',':'),ensure_ascii=False),encoding='utf-8')
        if tmp.stat().st_size>MAX_BYTES: tmp.unlink(); raise ValueError('Catalog exceeds safety size')
        new_index=_build(_combined(groups))
        tmp.replace(p)
        with _LOCK:
            _INDEX=new_index; _PATH=p
    return len(groups[name]['rows'])

def stats():
    with _LOCK:
        groups=_combined(_load())
        return {k:len(v.get('rows',[])) for k,v in groups.items()}

def _choose(rows, trim, drivetrain, model='', engine=''):
    d=drive(drivetrain) or trim_drive(trim)
    def trimkey(s):
        return key(re.sub(r'\s+(?:AWD|FWD|RWD|4WD|4x4|quattro|SH-AWD|4MOTION|4MATIC|S-AWC)$','',str(s),flags=re.I))
    t=trimkey(trim)
    wanted=configuration_fuel(model,trim,engine)
    def fuel(r): return (r[8] if len(r)>8 else '') or variant(r[2]+' '+r[3])
    def body(text):
        words=key(text)
        return next((marker for marker in ('convertible','hatchback','wagon','sedan','coupe') if marker in words),'')
    wanted_body=body(model+' '+trim)
    compatible=[r for r in rows if (not d or r[4]==d or not r[4]) and (not wanted or not fuel(r) or fuel(r)==wanted) and (not wanted_body or not body(r[2]+' '+r[3]) or body(r[2]+' '+r[3])==wanted_body)]
    matches=[r for r in compatible if t and trimkey(r[3])==t]
    if d and any(r[4]==d for r in matches): matches=[r for r in matches if r[4]==d]
    if matches:
        if len({r[5] for r in matches})==1:
            r=matches[0]
            # Unknown drivetrain or powertrain may support display, not a close comparison.
            if d and not r[4]: return r,'model_base'
            if wanted and not fuel(r): return r,'model_base'
            if wanted_body and not body(r[2]+' '+r[3]): return r,'model_base'
            if len({fuel(r) for r in matches if fuel(r)})>1: return r,'model_base'
            if not wanted and fuel(r) in ('hybrid','phev','ev'): return r,'model_base'
            return r,'close'
        return None,'unknown'
    if compatible:
        # A known hybrid/EV must never fall back to a combustion starting price.
        if wanted: compatible=[r for r in compatible if fuel(r)==wanted]
        if wanted_body: compatible=[r for r in compatible if body(r[2]+' '+r[3])==wanted_body]
        if d: compatible=[r for r in compatible if r[4]==d]
        if compatible: return min(compatible,key=lambda r:r[5]),'model_base'
    return None,'unknown'

def lookup(v):
    m,n,t=normalize_model_trim(v.make,v.model,v.trim)
    rows=index().get((key(m),key(n)),{})
    if not rows: return {}
    out={}; r,conf=_choose(rows.get(v.year,[]),t,v.drivetrain,n,v.fuel_type or v.engine)
    if r:
        out.update(original_msrp=r[5],original_msrp_source=r[6],original_msrp_source_url=r[7],original_msrp_confidence=conf)
    if not is_known_discontinued(m,n,date.today().year)[0]:
        years=sorted((y for y in rows if max(v.year,date.today().year-1)<=y<=date.today().year+1),reverse=True)
        choices=[]
        for y in years:
            r,conf=_choose(rows[y],t,v.drivetrain,n,v.fuel_type or v.engine)
            if r: choices.append((conf=='close',y,r,conf))
        if choices:
            _,y,r,conf=max(choices,key=lambda x:(x[0],x[1]))
            out.update(latest_new_price=r[5],latest_model_year=y,latest_model_trim=f'{r[2]} {r[3]}'.strip(),latest_new_price_source=r[6],latest_new_price_source_url=r[7],latest_new_price_confidence=conf,latest_model_match='close' if conf=='close' else 'approximate')
    if out: out.update(catalog_match='bulk_import',status='bundled')
    return out

PRICE_RANK={'verified':3,'close':2,'model_base':1,'unknown':0}
PRICE_FIELDS={
    'original_msrp':('original_msrp','original_msrp_confidence','original_msrp_source','original_msrp_source_url'),
    'latest_new_price':('latest_new_price','latest_new_price_confidence','latest_new_price_source','latest_new_price_source_url','latest_model_year','latest_model_trim','latest_model_match'),
}
def current_year_valid(year, vehicle_year=0):
    return type(year) is int and max(vehicle_year,date.today().year-1)<=year<=date.today().year+1

def clean_reference(payload,v):
    out=dict(payload or {})
    if out.get('original_msrp') is not None and not price(out['original_msrp']):
        for k in PRICE_FIELDS['original_msrp']: out.pop(k,None)
    if out.get('latest_new_price') and (not price(out['latest_new_price'])
        or not current_year_valid(out.get('latest_model_year'),v.year)
        or out.get('latest_model_match')=='discontinued'
        or not reference_variant_compatible(v.make,v.model,v.trim,out.get('latest_model_trim',''))):
        lifecycle=out.get('latest_model_match')=='discontinued'
        for k in PRICE_FIELDS['latest_new_price']:
            if not lifecycle or k not in ('latest_model_year','latest_model_match'): out.pop(k,None)
        for k in list(out):
            if k.startswith('comparable_new_'): out.pop(k,None)
    return out

def merge(primary, extra):
    out=dict(primary or {})
    extra=extra or {}
    for p,fields in PRICE_FIELDS.items():
        if not price(extra.get(p)): continue
        old=PRICE_RANK.get(out.get(p+'_confidence','unknown'),0)
        new=PRICE_RANK.get(extra.get(p+'_confidence','unknown'),0)
        if p=='latest_new_price':
            if out.get('latest_model_match')=='discontinued': continue
            if not current_year_valid(extra.get('latest_model_year')): continue
            old_valid=current_year_valid(out.get('latest_model_year'))
            replace=not out.get(p) or not old_valid or (new>old) or (new==old and extra['latest_model_year']>(out.get('latest_model_year') or 0))
        else:
            replace=not out.get(p) or new>old
        # Corrected, source-audited owned prices must reach listings cached
        # before the correction, without displacing stronger independent evidence.
        previous_source=str(out.get(p+'_source') or '')
        incoming_source=str(extra.get(p+'_source') or '')
        old_audit=re.fullmatch(r'CarScout / OEM audited r(\d+)',previous_source)
        new_audit=re.fullmatch(r'CarScout / OEM audited r(\d+)',incoming_source)
        audit_upgrade=bool(new_audit and (previous_source=="CarScout / published MSRP" or
            (old_audit and int(new_audit[1])>int(old_audit[1]))))
        if audit_upgrade and new>=old and (p!='latest_new_price' or
                (out.get('latest_model_match')!='discontinued' and extra.get('latest_model_year')==out.get('latest_model_year'))):
            replace=True
        if not replace: continue
        for k in fields:
            out.pop(k,None)
            if k in extra: out[k]=extra[k]
    return out or None

def download(url, cancel=lambda:False):
    start=time.monotonic(); data=bytearray()
    with requests.get(url,timeout=(5,10),stream=True,headers={'User-Agent':'CarScoutFree/0.25 (public catalog download)'}) as r:
        r.raise_for_status()
        for chunk in r.iter_content(65536):
            if cancel() or time.monotonic()-start>45: raise TimeoutError('Download cancelled or timed out')
            data.extend(chunk)
            if len(data)>MAX_BYTES: raise ValueError('Download too large')
    return bytes(data)

def sync(progress, cancel=lambda:False, force=False):
    errors=[]; successes=0
    def run(name, url, parser):
        nonlocal successes
        if cancel(): return
        old=_load().get(name,{})
        if not force and time.time()-old.get('updated',0)<7*86400: return
        try:
            progress(f'Downloading {name}…',False)
            rows=parser(download(url,cancel))
            if cancel(): return
            n=replace_source(name,rows); successes+=1
            progress(f'{name}: {n:,} usable MSRP rows',True)
        except Exception as e:
            errors.append(f'{name}: {str(e)[:180]}'); progress(errors[-1],False)
    # Trimslate currently contains no MSRP; retain explicit manual import only.
    if not cancel():
        try:
            manifest=json.loads(download(REPO+'catalog/manifest.json',cancel))
            slugs=[b['slug'] for b in manifest['brands'] if re.fullmatch(r'[a-z0-9-]+',b.get('slug',''))]
            priority=['toyota','honda','ford','chevrolet','nissan','hyundai','kia','bmw','mercedes-benz','audi','lexus','subaru','mazda','volkswagen','jeep']
            slugs=sorted(set(slugs),key=lambda s:(priority.index(s) if s in priority else len(priority),s))
            for slug in slugs:
                if cancel(): break
                run('Car Catalog / '+slug, REPO+'data/'+slug+'.json',parse_brand)
                if len(errors)>=5 and successes==0: break # source outage, retry manually later
        except Exception as e: errors.append(f'Car Catalog manifest: {str(e)[:180]}')
    return successes,errors

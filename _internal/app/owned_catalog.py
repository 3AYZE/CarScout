"""CarScout-maintained US pricing snapshots. Separate transactional SQLite store.

GitHub Contents API supplies an authenticated data-only update, with Git blob
checksum verification and monotonically increasing revisions. No executable code
is accepted from the catalog. The bundled CSV remains available offline.
"""
from __future__ import annotations
import base64, csv, hashlib, io, os, sqlite3, threading
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlparse
import requests
from . import store, bulk_catalog as bc
from .vehicle_identity import normalize_model_trim, is_known_discontinued

SEED=Path(__file__).parent/"catalog_owned"/"msrp.csv"
REPO_PATH="_internal/app/catalog_owned/msrp.csv"
BRANCH="codex/catalog-reliability-v024"
MAX_BYTES=1024*1024
LOCK=threading.RLock()
_READY=set()
FIELDS="revision year make model trim drivetrain powertrain msrp currency scope destination source_url published_date checked_date note".split()

def db_path():
    return Path(store.DB).parent/"owned_msrp.sqlite3"

def parse(data):
    if not 0<len(data)<=MAX_BYTES: raise ValueError("Catalog size invalid")
    reader=csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    if reader.fieldnames!=FIELDS: raise ValueError("Catalog schema mismatch")
    revision=None; records=[]; seen=set()
    for line in reader:
        if None in line or any(v is None for v in line.values()): raise ValueError("Malformed CSV row")
        rev=int(line["revision"])
        if rev<1 or (revision is not None and rev!=revision): raise ValueError("Mixed or invalid revision")
        revision=rev
        if line["currency"]!="USD" or line["scope"] not in {"trim","model_base"} or line["destination"] not in {"excluded","included","unknown"}: raise ValueError("Invalid price basis")
        if line["scope"]=="trim" and not line["trim"].strip(): raise ValueError("Missing trim")
        if line["scope"]=="model_base" and line["trim"].strip(): raise ValueError("Invalid base trim")
        if line["powertrain"] not in {"ice","hybrid","phev","ev",""}: raise ValueError("Invalid fuel")
        if line["drivetrain"] not in {"","FWD","RWD","AWD","4WD"}: raise ValueError("Invalid drivetrain")
        date.fromisoformat(line["checked_date"])
        if line["published_date"]: date.fromisoformat(line["published_date"])
        u=urlparse(line["source_url"])
        if u.scheme!="https" or not u.hostname: raise ValueError("Invalid source URL")
        r=bc.record(line["year"],line["make"],line["model"],line["trim"],line["drivetrain"],line["msrp"],"CarScout / published MSRP",line["source_url"],line["powertrain"])
        if not r: raise ValueError("Invalid vehicle price")
        ident=(r[0],bc.key(r[1]),bc.key(r[2]),bc.key(r[3]),r[4],r[8],line["scope"])
        if ident in seen: raise ValueError("Duplicate price identity")
        seen.add(ident)
        records.append((*r,line["scope"],line["destination"],line["published_date"],line["checked_date"],line["note"],ident[1],ident[2]))
    if not records: raise ValueError("Empty catalog")
    return revision,records

def _connect():
    path=db_path();path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path,timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, digest TEXT NOT NULL)")
    c.execute("""CREATE TABLE IF NOT EXISTS prices (year INTEGER,make TEXT,model TEXT,trim TEXT,drive TEXT,amount INTEGER,source TEXT,url TEXT,fuel TEXT,scope TEXT,destination TEXT,published TEXT,checked TEXT,note TEXT,make_key TEXT,model_key TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS model_year ON prices(make_key,model_key,year)")
    return c

def install(data):
    rev,rows=parse(data)
    digest=hashlib.sha256(data).hexdigest()
    with LOCK, closing(_connect()) as c:
        with c:
            old=c.execute("SELECT revision,digest FROM metadata WHERE id=1").fetchone()
            if old and rev<old[0]: return False
            if old and rev==old[0]:
                if digest==old[1]: return False
                raise ValueError("Catalog revision must increase when content changes")
            c.execute("DELETE FROM prices")
            c.executemany("INSERT INTO prices VALUES ("+",".join("?" for _ in range(16))+")",rows)
            c.execute("INSERT OR REPLACE INTO metadata VALUES (1,?,?)",(rev,digest))
    return True

def ensure():
    p=db_path()
    with LOCK:
        if p in _READY and p.exists(): return
        install(SEED.read_bytes())
        _READY.add(p)

def stats():
    ensure()
    with closing(_connect()) as c:
        return c.execute("SELECT COUNT(*) FROM prices").fetchone()[0]

def lookup(v):
    ensure()
    make,model,trim=normalize_model_trim(v.make,v.model,v.trim)
    if bc.key(make)=="honda" and bc.key(model)=="crv" and v.year in (2023,2024):
        trim={"sport":"Sport Hybrid","sportl":"Sport-L Hybrid","sporttouring":"Sport Touring Hybrid"}.get(bc.key(trim),trim)
    with closing(_connect()) as c:
        records=c.execute("SELECT year,make,model,trim,drive,amount,source,url,fuel,scope,destination,published,checked,note FROM prices WHERE make_key=? AND model_key=? ORDER BY year DESC",(bc.key(make),bc.key(model))).fetchall()
    years={}
    for r in records: years.setdefault(r[0],[]).append(r)
    def choose(y):
        candidates=[r for r in years.get(y,[]) if r[9]=="trim"]
        r,conf=bc._choose(candidates,trim,v.drivetrain,model,v.fuel_type or v.engine)
        if r:
            # Unknown destination basis is still a published MSRP snapshot, not an OTD quote.
            return r,("close" if r[13].startswith("secondary MSRP reference") else "verified") if conf=="close" else conf
        if candidates: return None,"unknown"
        wanted=bc.configuration_fuel(model,trim,v.fuel_type or v.engine)
        base=[r for r in years.get(y,[]) if r[9]=="model_base" and wanted in ("","ice") and not v.drivetrain]
        return (base[0],"model_base") if base else (None,"unknown")
    out={}
    r,conf=choose(v.year)
    if r: out.update(original_msrp=r[5],original_msrp_source=r[6],original_msrp_source_url=r[7],original_msrp_confidence=conf)
    if not is_known_discontinued(make,model,date.today().year)[0]:
        options=[]
        for y in years:
            if bc.current_year_valid(y,v.year):
                r,conf=choose(y)
                if r: options.append((bc.PRICE_RANK[conf],y,r,conf))
        if options:
            _,y,r,conf=max(options,key=lambda x:(x[0],x[1]))
            out.update(latest_new_price=r[5],latest_model_year=y,latest_model_trim=f"{r[2]} {r[3]} {r[4]}".strip(),latest_new_price_source=r[6],latest_new_price_source_url=r[7],latest_new_price_confidence=conf,latest_model_match="close" if conf in ("verified","close") else "approximate")
    if out: out.update(catalog_match="carscout_owned",status="bundled")
    return out

def sync(token="",cancel=lambda:False):
    from . import updater
    ensure()
    url=f"{updater.API}/contents/{REPO_PATH}"
    with requests.get(url,params={"ref":BRANCH},headers=updater._headers(token),timeout=(5,12)) as response:
        updater._check_response(response)
        meta=response.json()
    if cancel(): return False
    size=meta.get("size")
    if type(size) is not int or not 0<size<=MAX_BYTES or meta.get("encoding")!="base64" or not isinstance(meta.get("content"),str): raise ValueError("Catalog response invalid or exceeds 1 MiB")
    data=base64.b64decode("".join(meta["content"].split()),validate=True)
    if len(data)!=size or hashlib.sha1(b"blob "+str(size).encode()+b"\0"+data).hexdigest()!=meta.get("sha"): raise ValueError("Catalog checksum mismatch")
    if cancel(): return False
    return install(data)

"""Conservative evidence handling; asking-price estimates are not sales appraisals."""
from datetime import datetime, timezone, timedelta
from statistics import median
import re
from collections import defaultdict
from .models import RepairIssue
from .vehicle_identity import normalize_model_trim
from .bulk_catalog import configuration_fuel

def timestamp(s):
    try:
        t=datetime.fromisoformat(s.replace('Z','+00:00'))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return datetime.min.replace(tzinfo=timezone.utc)

def fresh(v, days=3):
    return timestamp(v.last_checked) >= datetime.now(timezone.utc)-timedelta(days=days) and not any(x in v.availability_status.lower() for x in ('sold','removed','unavailable'))

def new_price_fresh(v):
    return timestamp(v.comparable_new_checked)>=datetime.now(timezone.utc)-timedelta(days=2) and bool(v.comparable_new_url)

def merge(a,b):
    # Keep price, dealer and deal URL together from latest observation. Retain risks
    # from both sources until explicitly reconciled by independent evidence.
    primary, other=(b,a) if timestamp(b.last_checked)>=timestamp(a.last_checked) else (a,b)
    v=primary.model_copy(deep=True)
    v.source_links={**a.source_links,**b.source_links}
    for x in (a,b):
        if x.source and x.source_url: v.source_links[x.source]=x.source_url
    v.history_conflicts=list(dict.fromkeys(a.history_conflicts+b.history_conflicts))
    for field in ('owners','accidents','structural_damage','airbag_deployment','rental_or_fleet','title_status'):
        x,y=getattr(a,field),getattr(b,field)
        known=[z for z in (x,y) if z is not None and z!='unknown']
        if not known: continue
        if len(known)==2 and x!=y:
            msg=f'{field}: {a.source or "earlier record"}={x}; {b.source or "later record"}={y}'
            if msg not in v.history_conflicts: v.history_conflicts.append(msg)
        if field=='title_status':
            risk={'clean':0,'other':1,'lemon':2,'rebuilt':3,'salvage':4,'junk':5,'flood':6}
            val=max(known,key=lambda z:risk.get(z,1))
        else: val=max(known)
        setattr(v,field,val)
    for field in ('image_url','engine','transmission','drivetrain','body_style','fuel_type','mpg_combined','service_records','maintenance_gap','condition_notes'):
        if getattr(v,field) in (None,''): setattr(v,field,getattr(other,field))
    issues={i.name.casefold():i for i in other.repair_issues}
    for i in primary.repair_issues:
        old=issues.get(i.name.casefold())
        if old is None or (i.safety_critical, i.urgency=='Critical',i.status=='confirmed') >= (old.safety_critical,old.urgency=='Critical',old.status=='confirmed'): issues[i.name.casefold()]=i
    v.repair_issues=list(issues.values())
    v.history_conflicts=v.history_conflicts[-30:]
    return v

def market_estimates(vehicles):
    groups=defaultdict(list)
    def key(v):
        m,n,t=normalize_model_trim(v.make,v.model,v.trim)
        return (v.year,m.casefold(),n.casefold(),t.casefold(),v.drivetrain.casefold(),v.search_location.casefold(),v.search_radius_miles,v.title_status,configuration_fuel(n,t,v.fuel_type or v.engine))
    for v in vehicles:
        # Unknown trim/title/drivetrain aren't assumed equivalent. Exclude known damage.
        if fresh(v) and v.trim and v.drivetrain and v.title_status=='clean' and v.accidents==0 and v.structural_damage is False and not v.repair_issues and not v.history_conflicts and v.search_location and v.distance_miles is not None and (v.search_radius_miles is None or v.distance_miles<=v.search_radius_miles):
            groups[key(v)].append(v)
    for v in vehicles:
        v.local_market_value=None; v.market_sample_count=0
        unique={}
        for x in groups.get(key(v),[]):
            if x.id==v.id or (v.vin and x.vin and x.vin.upper()==v.vin.upper()) or abs(x.mileage-v.mileage)>max(5000,v.mileage*.20): continue
            identity=('vin',x.vin.upper()) if x.vin else ('url',x.source_url.split('?')[0]) if x.source_url else ('id',x.id)
            old=unique.get(identity)
            if old is None or timestamp(x.last_checked)>timestamp(old.last_checked): unique[identity]=x
        peers=[x.price for x in unique.values()]
        if len(peers)>=3:
            v.local_market_value=round(median(peers)); v.market_sample_count=len(peers)

def disclosed_issues(text):
    # Narrow affirmative patterns only. Never diagnose a component from a symptom.
    rules=[('Brake failure',r'\b(?:brakes? (?:failed|not working|do not work)|brake failure)\b',True,'Critical'),('Transmission slipping',r'\btransmission (?:is )?slipping\b',False,'High'),('Check engine light',r'\bcheck engine light (?:is )?(?:on|illuminated)\b',False,'Medium'),('Engine overheating',r'\bengine (?:is )?overheating\b',True,'Critical'),('Cracked windshield',r'\b(?:cracked windshield|windshield (?:is )?cracked)\b',False,'Medium')]
    out=[]
    for name,pattern,safety,urgency in rules:
        for m in re.finditer(pattern,text or '',re.I):
            prefix=(text or '')[max(0,m.start()-45):m.start()]
            if re.search(r'\b(?:no|not|without|fixed|repaired|previous)\b[^.!?;]*$',prefix,re.I): continue
            out.append(RepairIssue(name=name,status='suspected',safety_critical=safety,urgency=urgency,notes='Listing disclosure; inspection required. No vehicle-specific cost verified.')); break
    return out

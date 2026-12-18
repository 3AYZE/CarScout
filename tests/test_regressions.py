import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '_internal'))
from app import bulk_catalog as bc, store
from app.models import VehicleListing, SearchFilters, RepairIssue
from app.scoring import score
from app.vehicle_identity import split_vehicle_title
from app.evidence import merge, fresh
from app.providers.live import _mileage_value, _price_value

YEAR = date.today().year

def car(**updates):
    values=dict(id='test', year=YEAR, make='Honda',model='Civic',trim='LX',drivetrain='FWD', price=24200,mileage=23000, owners=1,accidents=0,title_status='clean',structural_damage=False, distance_miles=10,last_checked=datetime.now(timezone.utc).isoformat())
    return VehicleListing(**(values|updates))

def row(trim='LX', drive='FWD', price=24695, fuel='ice',year=YEAR):
    return bc.record(year,'Honda','Civic',trim,drive,price,'test','https://www.honda.com/',fuel)

@pytest.fixture
def catalog(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DB',tmp_path/'carscout.db')
    monkeypatch.setattr(bc,'SEED_DIR',tmp_path/'seed')
    monkeypatch.setattr(bc,'_SEED',None)
    monkeypatch.setattr(bc,'_INDEX',None)
    monkeypatch.setattr(bc,'_PATH',None)
    return tmp_path

def test_hyphenated_make():
    assert split_vehicle_title('2024 Mercedes-Benz C-Class C 300') == (2024,'Mercedes-Benz','C-Class','C 300')

def test_unhyphenated_make():
    assert split_vehicle_title('2024 Mercedes Benz C-Class C 300') == (2024,'Mercedes-Benz','C-Class','C 300')

def test_price_and_mileage():
    assert _price_value('$500 monthly payment, vehicle price $24,999')==24999
    assert _price_value('Stock #123456') is None
    assert _mileage_value('15 mi away, 35,000 miles')==35000

def test_conflicting_prices_are_not_guessed():
    assert bc._choose([row(price=25000),row(price=26000)],'LX','FWD')==(None,'unknown')

def test_drive_suffix_is_respected():
    r=row(trim='LX AWD',drive='')
    assert r[4]=='awd'
    assert bc._choose([r],'LX','FWD')==(None,'unknown')
    assert bc._choose([r],'LX','AWD')[1]=='close'

def test_wrong_drive_metadata_rejected():
    assert row(trim='LX AWD',drive='FWD') is None

def test_hybrid_does_not_use_gas_reference():
    assert bc._choose([row(trim='LX')],'Sport Hybrid','FWD','Civic','')==(None,'unknown')

def test_known_hybrid_not_matched_to_explicit_ice():
    assert bc._choose([row(trim='Sport',fuel='ice')],'Sport','FWD','Civic','Hybrid')==(None,'unknown')

def test_csv_unconfirmed_and_missing_prices():
    raw=b'year,make,model,trim,msrp,confirmed,drivetrain,powertrain\n2025,Honda,Civic,LX,25000,true,FWD,ice\n2025,Honda,Civic,Sport,28000,false,FWD,ice\n2025,Honda,Civic,EX,,true,FWD,ice\n'
    rows=bc.parse_csv(raw)
    assert len(rows)==1 and rows[0][5]==25000

def test_real_upstream_shape():
    # Exact representative fields from upstream Honda 2026 Civic data; no network.
    raw={'brand':'Honda','models':[{'model':'Civic','model_year':2026,'trims':[{'trim':'LX','msrp_base':24695,'powertrain':{'type':'ice','drivetrain':'FWD'},'sources':{'msrp_base':'https://www.hondainfocenter.com/2026/Civic-Sedan/'}}]},{'model':'test','trims':None}]}
    rows=bc.parse_brand(json.dumps(raw))
    assert len(rows)==1 and rows[0][5:]==[24695,bc.REPO_CREDIT,'https://www.hondainfocenter.com/2026/Civic-Sedan/','ice']

def test_persisted_import(catalog):
    bc.replace_source('test',[row()]); first=bc.lookup(car())
    bc._INDEX=None
    assert bc.lookup(car())==first
    assert first['latest_model_match']=='close'
    assert bc.stats()['test']==1

def test_empty_update_preserves_previous(catalog):
    bc.replace_source('test',[row()])
    with pytest.raises(ValueError): bc.replace_source('test',[])
    assert bc.lookup(car())['original_msrp']==24695

def test_seed_offline(catalog):
    bc.SEED_DIR.mkdir()
    (bc.SEED_DIR/'honda.json').write_text(json.dumps({'brand':'Honda','models':[{'model':'Civic','model_year':YEAR,'trims':[{'trim':'LX','msrp_base':24695,'powertrain':{'type':'ice','drivetrain':'FWD'},'sources':{'msrp_base':'https://www.honda.com/'}}]}]}))
    assert bc.lookup(car())['original_msrp']==24695
    assert bc.stats()['Car Catalog / honda']==1
    bc.replace_source('Car Catalog / honda',[row(price=25000)])
    assert bc.lookup(car())['original_msrp']==25000

def test_approximate_price_cautions_without_verified_offer(catalog):
    bc.replace_source('test',[row()]); v=car(**{k:val for k,val in bc.lookup(car()).items() if k in VehicleListing.model_fields})
    b=score(v,SearchFilters())
    assert 'USED_TOO_CLOSE_TO_NEW' in b.reason_codes
    assert b.recommendation=='POOR VALUE'
    assert b.excluded
    assert 'BUY_NEW_ALTERNATIVE_STRONG' not in b.reason_codes

def test_approximate_price_cannot_make_buy_recommendation():
    v=car(price=12000,local_market_value=24000,latest_model_year=YEAR,latest_model_match='close',latest_new_price=25000,latest_new_price_confidence='close',reliability=10,service_records=20)
    b=score(v,SearchFilters())
    assert b.recommendation not in {'BUY','STRONG BUY'}
    assert 'USED_DISCOUNT_STRONG' not in b.reason_codes

def test_discontinued_is_not_overwritten():
    assert bc.merge({'latest_model_match':'discontinued'},{'latest_new_price':30000,'latest_model_year':YEAR,'latest_model_match':'close'})=={'latest_model_match':'discontinued'}

def test_history_and_critical_safety_preserved():
    v=merge(car(title_status='salvage'),car(title_status='clean'))
    assert v.title_status=='salvage' and v.history_conflicts
    v=car(repair_issues=[RepairIssue(name='Brake failure',safety_critical=True,urgency='Critical')])
    assert score(v,SearchFilters()).recommendation=='AVOID'

def test_saved_data_preserved(catalog):
    store.init(); store.save_car(car().model_dump()); store.set_setting('test',42)
    bc.replace_source('test',[row()]); store.init()
    assert len(store.list_saved())==1 and store.get_setting('test')==42

def test_stale_listing():
    assert not fresh(car(last_checked='2020-01-01T00:00:00+00:00'))


def test_body_variant_is_not_substituted():
    assert bc._choose([row(trim='Sport Sedan')],'Sport Hatchback','FWD','Civic','')==(None,'unknown')

def test_shipped_catalog_is_readable_when_present():
    paths=sorted(bc.SEED_DIR.glob('*.json'))
    if not paths:
        pytest.skip('Bundled upstream snapshot is included in the GitHub source tree, not the local development fixture')
    total=0
    for p in paths:
        obj=json.loads(p.read_text(encoding='utf-8'))
        assert obj.get('upstream_blob_sha') and obj.get('upstream_path')
        rows=bc.parse_brand(p.read_bytes())
        assert rows, p.name
        total+=len(rows)
    assert len(paths)>=16 and total>=700


def test_bundled_wrong_drivetrain_and_hybrid():
    from app.bundled_prices import lookup
    assert 'original_msrp' not in lookup(car(year=2025,make='Toyota',model='Corolla',trim='LE',drivetrain='AWD'))
    assert 'original_msrp' not in lookup(car(year=2025,make='Toyota',model='Corolla',trim='LE',engine='Hybrid'))
    assert lookup(car(year=2025,make='Toyota',model='Corolla',trim='LE'))['original_msrp']==22325

def test_bundled_crv_hybrid_alias():
    from app.bundled_prices import lookup
    v=car(year=2024,model='CR-V',trim='Sport',drivetrain='AWD')
    assert lookup(v)['original_msrp']==35200

def test_configuration_cache_isolates_fuel():
    from app.research_catalog import catalog_key, trim_key, market_key
    gas=car(engine='Gasoline')
    hybrid=car(engine='Hybrid')
    assert catalog_key(gas)!=catalog_key(hybrid)
    assert trim_key(gas)!=trim_key(hybrid)
    assert market_key(gas)!=market_key(hybrid)

def test_latest_compatible_year_and_future_exclusion(catalog):
    bc.replace_source('test',[row(year=YEAR,price=25000),row(year=YEAR+1,drive='AWD',price=27000),row(year=YEAR+2,price=28000)])
    result=bc.lookup(car())
    assert result['latest_model_year']==YEAR
    assert result['latest_new_price']==25000

def test_malformed_brand_and_url():
    data={'brand':'Honda','models':[{'model':'Civic','model_year':YEAR,'trims':1}]}
    assert bc.parse_brand(json.dumps(data))==[]
    assert bc.record(YEAR,'Honda','Civic','LX','FWD',25000,'test','https://[bad') is None
    assert row(trim='Sport Hybrid',fuel='ice') is None

def test_invalid_replacement_preserves_previous(catalog):
    bc.replace_source('test',[row()])
    with pytest.raises(ValueError): bc.replace_source('test',[[YEAR,'Honda']])
    assert bc.lookup(car())['original_msrp']==24695

def test_corrupt_local_group_does_not_break_catalog(catalog):
    bc.replace_source('test',[row()])
    p=bc._path()
    data=json.loads(p.read_text())
    data['bad']={'rows':None}
    data['bad2']={'rows':[[YEAR,'Honda','Civic','LX','FWD',25000,'test','https://[bad','ice']]}
    p.write_text(json.dumps(data))
    bc._INDEX=None
    assert bc.lookup(car())['original_msrp']==24695
    assert bc.stats()=={'test':1}

def test_discontinued_cached_price_not_presented(catalog):
    from app.research_catalog import VehicleCatalog, catalog_key
    store.init()
    v=car(year=2022,make='Dodge',model='Challenger',trim='SXT')
    store.set_vehicle_reference(catalog_key(v),{'original_msrp':30000,'latest_new_price':35000,'latest_model_year':YEAR,'latest_model_match':'close'})
    result=VehicleCatalog().get(v)
    assert result['original_msrp']==30000
    assert result['latest_model_match']=='discontinued'
    assert not result.get('latest_new_price')


@pytest.mark.parametrize("model,trim,year,drive,expected",[
    ("Civic Sedan","LX",2022,"FWD",21900),
    ("Civic","LX",2023,"FWD",23450),
    ("Civic","LX",2024,"FWD",23950),
    ("Civic","Hatchback LX",2024,"FWD",24950),
    ("Civic Hatchback","Sport Touring",2023,"FWD",31250),
    ("CR-V","EX",2022,"AWD",29760),
    ("CR-V","Sport",2023,"AWD",33950),
    ("Sentra","SR",2024,"FWD",23720),
])
def test_historical_manufacturer_prices(model,trim,year,drive,expected):
    from app.bundled_prices import lookup
    v=car(year=year,make="Nissan" if model=="Sentra" else "Honda",model=model,trim=trim,drivetrain=drive)
    result=lookup(v)
    assert result["original_msrp"]==expected
    assert result["original_msrp_confidence"]=="verified"
    assert result["original_msrp_source_url"].startswith("https://")

def test_civic_body_identity():
    assert split_vehicle_title("2024 Honda Civic Hatchback LX")== (2024,"Honda","Civic Hatchback","LX")
    assert split_vehicle_title("2024 Honda Civic Sedan LX")== (2024,"Honda","Civic","LX")

def test_market_estimates_unique_vins_and_fuel():
    from app.evidence import market_estimates
    base=dict(search_location="Las Vegas, NV",search_radius_miles=50,engine="Gasoline")
    target=car(**base)
    peers=[car(**(base|dict(id="a",vin="TESTVIN0000000001",price=20000))),car(**(base|dict(id="b",vin="TESTVIN0000000001",price=20000))),car(**(base|dict(id="c",vin="TESTVIN0000000002",price=22000))),car(**(base|dict(id="d",vin="TESTVIN0000000003",engine="Hybrid",price=40000)))]
    market_estimates([target]+peers)
    assert target.local_market_value is None
    peers.append(car(**(base|dict(id="e",vin="TESTVIN0000000004",price=24000))))
    market_estimates([target]+peers)
    assert target.local_market_value==22000
    assert target.market_sample_count==3


def test_csv_import_report_counts_missing_and_rejected_rows():
    raw=b'year,make,model,trim,msrp,confirmed,drivetrain,powertrain\n2025,Honda,Civic,LX,25000,true,FWD,ice\n2025,Honda,Civic,LX,,false,FWD,ice\n2025,Honda,Civic,LX,20000,false,FWD,ice\n2025,Honda,Civic,LX,no,true,FWD,ice\n2025,Honda,Civic,LX AWD,25000,true,FWD,ice\n'
    rows,counts=bc.csv_import_report(raw)
    assert len(rows)==1
    assert counts==dict(total=5,missing_msrp=1,invalid_msrp=1,unconfirmed_msrp=1,invalid_configuration=1,usable=1)


def test_screenshot_corolla_excluded_even_with_unknown_history():
    v=car(year=YEAR-1,make="Toyota",model="Corolla",trim="",price=23120,mileage=30767,
          owners=None,accidents=None,title_status="unknown",structural_damage=None,
          original_msrp=22325,original_msrp_confidence="model_base",
          latest_new_price=23325,latest_new_price_confidence="model_base",
          latest_model_year=YEAR+1,latest_model_match="approximate")
    b=score(v,SearchFilters())
    assert b.excluded and b.recommendation=="POOR VALUE"
    assert "POOR_DEAL_FILTERED" in b.reason_codes
    assert not score(v.model_copy(update={"price":16500}),SearchFilters()).excluded

def test_known_premium_trim_not_excluded_by_base_msrp():
    v=car(trim="Touring",price=26000,mileage=30000,original_msrp=22000,
          original_msrp_confidence="model_base",latest_new_price=24000,
          latest_new_price_confidence="model_base",latest_model_year=YEAR,latest_model_match="approximate")
    assert not score(v,SearchFilters()).excluded

def test_close_new_price_excludes_before_history_verification():
    v=car(price=24000,mileage=30000,owners=None,accidents=None,title_status="unknown",
          latest_new_price=25000,latest_new_price_confidence="close",
          latest_model_year=YEAR,latest_model_match="close")
    assert score(v,SearchFilters()).excluded

def test_missing_stale_and_discontinued_prices_not_value_excluded():
    assert not score(car(),SearchFilters()).excluded
    v=car(price=25000,latest_new_price=24000,latest_new_price_confidence="verified",
          latest_model_year=YEAR-2,latest_model_match="exact")
    assert not score(v,SearchFilters()).excluded
    v.latest_model_year=YEAR
    v.latest_model_match="discontinued"
    assert not score(v,SearchFilters()).excluded

def test_market_exclusion_requires_three_comparable_peers():
    v=car(price=25000,local_market_value=20000,market_sample_count=2)
    assert not score(v,SearchFilters()).excluded
    v.market_sample_count=3
    assert score(v,SearchFilters()).excluded

def test_missing_data_display_is_dash():
    from desktop_app import CarScoutApp,money,number,state_text,listing_source_text
    from types import SimpleNamespace
    v=car()
    stub=SimpleNamespace(_reference_conf_label=CarScoutApp._reference_conf_label)
    for kind in ("original","latest","comparable","new_equivalent"):
        for compact in (False,True):
            assert CarScoutApp.price_reference_text(stub,v,kind,compact=compact)=="-"
    assert money(None)==number(None)==state_text(None)==state_text("Unknown")==listing_source_text(v)=="-"
    assert money(0)=="$0" and number(0)=="0" and state_text(False)=="No"
    v.original_msrp=22000
    v.original_msrp_confidence="model_base"
    assert CarScoutApp.price_reference_text(stub,v,"original",compact=True)=="From $22,000"

def test_find_excludes_poor_deal_but_keeps_candidate_for_research(catalog):
    from desktop_app import CarScoutApp
    from types import SimpleNamespace
    app=SimpleNamespace(price_engine=SimpleNamespace(catalog=SimpleNamespace(get=lambda v:None)))
    bad=car(id="bad",price=24000,mileage=30000,latest_new_price=25000,
            latest_new_price_confidence="close",latest_model_year=YEAR,latest_model_match="close")
    good=car(id="good",price=17000,mileage=30000)
    candidates=[bad,good]
    results=CarScoutApp._score_and_sort(app,candidates,SearchFilters())
    assert [v.id for v,b in results]==["good"]
    assert len(candidates)==2


def test_ranger_raptor_is_separate(catalog):
    from app.vehicle_identity import normalize_model_trim
    assert split_vehicle_title("2023 Ford Ranger Raptor")== (2023,"Ford","Ranger Raptor","")
    assert normalize_model_trim("Ford","Ranger Raptor","Ranger Raptor")==("Ford","Ranger Raptor","")
    standard=bc.record(YEAR,"Ford","Ranger","XL","RWD",33350,"Ford","https://www.ford.com/","ice")
    raptor=bc.record(YEAR,"Ford","Ranger Raptor","Ranger Raptor","4WD",57070,"Ford","https://www.ford.com/","ice")
    bc.replace_source("Ford",[standard,raptor])
    assert bc.lookup(car(make="Ford",model="Ranger",trim="",drivetrain=""))["latest_new_price"]==33350
    assert bc.lookup(car(make="Ford",model="Ranger Raptor",trim="",drivetrain="4WD"))["latest_new_price"]==57070

def test_price_reference_components_preserve_verified():
    from app.providers.price_reference import apply_reference
    v=car(original_msrp=25000,original_msrp_confidence="verified",original_msrp_source="manufacturer",latest_new_price=26000,latest_new_price_confidence="verified",latest_model_year=YEAR,latest_model_match="close")
    apply_reference(v,dict(original_msrp=20000,original_msrp_confidence="model_base",latest_new_price=20000,latest_new_price_confidence="model_base",latest_model_year=YEAR+1,latest_model_match="approximate"))
    assert (v.original_msrp,v.original_msrp_source,v.latest_new_price,v.latest_model_year)==(25000,"manufacturer",26000,YEAR)
    apply_reference(v,dict(latest_new_price=28000,latest_new_price_confidence="verified",latest_model_year=YEAR+1,latest_model_match="close"))
    assert v.latest_new_price==28000

def test_stale_and_raptor_cached_reference_cleared():
    from app.providers.price_reference import apply_reference
    v=car(make="Ford",model="Ranger",trim="",latest_new_price=57070,latest_model_trim="Ranger Raptor",latest_new_price_confidence="model_base",latest_model_year=YEAR,latest_model_match="approximate")
    apply_reference(v,{})
    assert v.latest_new_price is None
    v.latest_new_price=35000;v.latest_model_year=YEAR-2
    apply_reference(v,{})
    assert v.latest_new_price is None

def test_latest_matching_trim_preferred_to_newer_base(catalog):
    bc.replace_source("test",[row(year=YEAR,price=25000),row(trim="Sport",year=YEAR+1,price=27000)])
    result=bc.lookup(car())
    assert result["latest_model_year"]==YEAR and result["latest_new_price"]==25000

def test_discount_floor_and_value_labels():
    from app.scoring import required_used_discount,deal_value_label
    v=car(mileage=30767,price=23120,latest_new_price=23325,latest_new_price_confidence="verified",latest_model_year=YEAR,latest_model_match="close")
    assert required_used_discount(v)>.20
    assert score(v,SearchFilters()).excluded
    good=v.model_copy(update={"price":15000})
    assert not score(good,SearchFilters()).excluded
    assert deal_value_label(good,score(good,SearchFilters())) in {"Good","Excellent"}
    unknown=car()
    assert deal_value_label(unknown,score(unknown,SearchFilters()))=="Unverified"

def test_historical_hrv_and_k5():
    from app.bundled_prices import lookup
    assert lookup(car(year=2024,model="HR-V",trim="Sport",drivetrain="AWD"))["original_msrp"]==27150
    assert lookup(car(year=2025,make="Kia",model="K5",trim="GT-Line",drivetrain="AWD"))["original_msrp"]==29590


@pytest.mark.parametrize("make,model,trim,category,match",[
    ("Ford","Mustang","GT","Sports / Performance",True),
    ("Honda","Civic","Sport","Sports / Performance",False),
    ("Honda","Civic","Type R","Sports / Performance",True),
    ("Ferrari","Roma","","Sports / Performance",True),
    ("Lamborghini","Urus","","Sports / Performance",False),
    ("Porsche","911","Carrera","Luxury",True),
    ("Toyota","4Runner","TRD Pro","Off-road",True),
    ("Honda","Odyssey","","Family",True),
    ("Nissan","Sentra","SV","Economy",True),
])
def test_category_options(make,model,trim,category,match):
    from app.vehicle_options import category_matches
    assert category_matches(car(make=make,model=model,trim=trim),category)==match

def test_selection_filters_apply_in_live_and_scoring():
    from app.providers.live import _cheap_matches
    v=car(make="Ford",model="Mustang",trim="GT Coupe Manual",drivetrain="RWD",engine="Gasoline")
    f=SearchFilters(makes=["Ford"],models=["Mustang"],vehicle_category="Sports / Performance",body_style="Coupe",fuel_type="Gasoline",drivetrain="RWD",transmission="Manual")
    assert _cheap_matches(v,f) and not score(v,f).excluded
    for field,value in [("makes",["Honda"]),("models",["Ranger"]),("body_style","Truck"),("fuel_type","Electric"),("drivetrain","AWD"),("transmission","Automatic")]:
        bad=f.model_copy(update={field:value})
        assert not _cheap_matches(v,bad) and score(v,bad).excluded

def test_unknown_options_do_not_match_explicit_filter():
    from app.vehicle_options import selection_reasons,body_style,fuel_type
    v=car(model="Civic",trim="",engine="",drivetrain="",transmission="")
    assert body_style(v)=="" and fuel_type(v)==""
    assert not selection_reasons(v,SearchFilters())
    assert len(selection_reasons(v,SearchFilters(fuel_type="Gasoline",transmission="Manual",body_style="Sedan")))==3

def test_expanded_models_and_brand_aliases():
    assert split_vehicle_title("2024 Ferrari 296 GTB")== (2024,"Ferrari","296 GTB","")
    assert split_vehicle_title("2023 Rolls-Royce Ghost")== (2023,"Rolls-Royce","Ghost","")
    assert split_vehicle_title("2023 Toyota GR Supra 3.0")== (2023,"Toyota","Supra","3.0")

def test_targeted_source_urls():
    from app.providers.live import TrueCarProvider, CarsComProvider, AutoTraderProvider
    f=SearchFilters(location="Las Vegas, NV",makes=["Ford"],models=["Mustang"],max_price=20000)
    assert "/listings/ford/mustang/price-below-20000/location-las-vegas-nv/" in TrueCarProvider().search_url(f)
    assert "/listings/body-coupe/location-las-vegas-nv/" in TrueCarProvider().search_url(SearchFilters(location=f.location,body_style="Coupe"))
    assert "Ford+Mustang" in CarsComProvider().search_url(f)
    assert "Ford+Mustang" in AutoTraderProvider().search_url(f)

def test_fresh_default_preferences_are_neutral(catalog):
    from desktop_app import CarScoutApp,DEFAULT_BRAND_PREFS
    store.init()
    state=CarScoutApp._default_find_state(None)
    assert state["location"]=="" and state["make"]=="Any" and state["rank"]=="Best overall"
    assert len(DEFAULT_BRAND_PREFS)>=50 and set(DEFAULT_BRAND_PREFS.values())=={"neutral"}


def test_reported_filter_attributes_and_merge():
    from app.vehicle_options import reported_attributes, fuel_type, transmission,body_style
    from app.evidence import merge
    attrs=reported_attributes("Fuel type: Gasoline Body style: Coupe Transmission: Manual")
    v=car(make="Ford",model="Mustang",trim="GT",**attrs)
    assert (fuel_type(v),transmission(v),body_style(v))==("Gasoline","Manual","Coupe")
    assert reported_attributes("Remote engine start Hybrid sound system")=={}
    assert reported_attributes("Fuel: Gasoline Fuel: Electric")=={}
    combined=merge(v,car(make="Ford",model="Mustang",trim="GT"))
    assert combined.fuel_type=="Gasoline" and combined.body_style=="Coupe"
    assert body_style(car(make="Subaru",model="Crosstrek",trim="Premium"))=="SUV / Crossover"

def test_explicit_fuel_isolates_pricing_cache():
    from app.research_catalog import catalog_key,market_key
    a=car(fuel_type="Gasoline"); b=car(fuel_type="Hybrid")
    assert catalog_key(a)!=catalog_key(b) and market_key(a)!=market_key(b)


def test_owned_catalog_seed_and_forester(catalog):
    from app import owned_catalog as oc
    from app.bundled_prices import lookup
    assert oc.stats()>=150
    for year,expected in [(2022,28895),(2023,29695),(2024,30295)]:
        v=car(year=year,make="Subaru",model="Forester",trim="Premium",drivetrain="AWD")
        r=lookup(v)
        assert r["original_msrp"]==expected and r["original_msrp_confidence"]=="verified"
        assert "subaru.com" in r["original_msrp_source_url"]
    assert oc.db_path().exists()

def test_owned_catalog_invalid_update_keeps_data(catalog):
    from app import owned_catalog as oc
    n=oc.stats()
    with pytest.raises(ValueError): oc.install(b"bad")
    assert oc.stats()==n
    data=oc.SEED.read_bytes()
    assert not oc.install(data)
    # Change only a note; a same-revision content change must be rejected.
    with pytest.raises(ValueError): oc.install(data.replace(b"migrated published snapshot",b"modified published snapshot",1))
    assert oc.stats()==n

def test_owned_catalog_revision_update(catalog):
    from app import owned_catalog as oc
    import csv,io
    n=oc.stats()
    data=oc.SEED.read_bytes()
    rows=list(csv.reader(io.StringIO(data.decode())))
    next_revision=str(int(rows[1][0])+1)
    for row in rows[1:]: row[0]=next_revision
    out=io.StringIO();csv.writer(out).writerows(rows)
    assert oc.install(out.getvalue().encode())
    assert not oc.install(data)
    assert oc.stats()==n

def test_preview_layout_and_theme_windows(catalog):
    import sys
    if sys.platform!="win32": pytest.skip("Windows GUI validation")
    from desktop_app import CarScoutApp,DARK,LIGHT
    app=CarScoutApp()
    try:
        app.ensure_price_reference=lambda *a,**kw:None
        for geometry in ("1180x700","1460x850"):
            app.geometry(geometry);app.update_idletasks()
            p=app.selection_panel
            before=(app.winfo_width(),app.winfo_height(),app.preview_host.winfo_width(),app.results_table.winfo_width())
            v=car(trim="Very long vehicle trim and equipment package "*5,engine="Long engine description "*10)
            p.set_vehicle(v,score(v,SearchFilters()));app.update_idletasks()
            after=(app.winfo_width(),app.winfo_height(),app.preview_host.winfo_width(),app.results_table.winfo_width())
            assert after==before
            p.clear();app.update_idletasks()
        assert app.theme=="dark" and app.cget("bg")==DARK["BG"]
        app._change_theme("light")
        assert app.cget("bg")==LIGHT["BG"] and store.get_setting("theme")=="light"
        app._change_theme("dark");app.update_idletasks()
        assert app.cget("bg")==DARK["BG"] and store.get_setting("theme")=="dark"
    finally:
        app._on_close()


def test_owned_rogue_historical_trim_prices(catalog):
    from app.bundled_prices import lookup
    for year,expected in [(2021,28740),(2022,29890),(2023,30550),(2024,31510)]:
        v=car(year=year,make="Nissan",model="Rogue",trim="SV",drivetrain="AWD")
        r=lookup(v)
        assert r["original_msrp"]==expected and r["original_msrp_confidence"]=="verified"
        assert "nissannews.com" in r["original_msrp_source_url"]

def test_owned_catalog_download_validation(catalog,monkeypatch):
    from app import owned_catalog as oc
    import csv,io,base64,hashlib
    oc.ensure()
    rows=list(csv.reader(io.StringIO(oc.SEED.read_text(encoding="utf-8"))))
    revision=str(int(rows[1][0])+1)
    for row in rows[1:]: row[0]=revision
    out=io.StringIO();csv.writer(out).writerows(rows)
    data=out.getvalue().encode()
    payload={"size":len(data),"encoding":"base64","content":base64.b64encode(data).decode(),"sha":hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()}
    class Response:
        status_code=200
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def raise_for_status(self): pass
        def json(self): return payload
    def get(url,**kwargs):
        assert "/contents/" in url and kwargs["headers"]["Authorization"]=="Bearer test-read-token"
        return Response()
    monkeypatch.setattr(oc.requests,"get",get)
    assert oc.sync("test-read-token")
    assert not oc.sync("test-read-token")
    payload["sha"]="0"*40
    with pytest.raises(ValueError,match="checksum"): oc.sync("test-read-token")
    assert oc.stats()==len(rows)-1


@pytest.mark.parametrize("year,make,model,trim,drive,fuel,amount,confidence",[
    (2025,"Honda","Accord","SE","FWD","Gasoline",30560,"verified"),
    (2026,"Honda","HR-V","Sport AWD","AWD","Gasoline",29500,"verified"),
    (2025,"INFINITI","QX60","PURE","FWD","Gasoline",50200,"verified"),
    (2024,"Volkswagen","Tiguan","S FWD","FWD","Gasoline",28880,"close"),
    (2023,"Volkswagen","Tiguan","SE 4MOTION","AWD","Gasoline",32080,"close"),
    (2022,"Volkswagen","Taos","SE 4MOTION","","Gasoline",29345,"close"),
    (2024,"Toyota","RAV4","Hybrid XLE Premium","AWD","Hybrid",36125,"close"),
    (2025,"Mitsubishi","Eclipse Cross","SE","AWD","Gasoline",30145,"verified"),
    (2026,"Nissan","Kicks","SV FWD","FWD","Gasoline",24470,"verified"),
    (2026,"Honda","Civic","Sport Hybrid","FWD","Hybrid",29395,"verified"),
])
def test_screenshot_catalog_coverage(catalog,year,make,model,trim,drive,fuel,amount,confidence):
    from app import owned_catalog as oc
    r=oc.lookup(car(year=year,make=make,model=model,trim=trim,drivetrain=drive,fuel_type=fuel))
    assert r["original_msrp"]==amount
    assert r["original_msrp_confidence"]==confidence

def test_unknown_trim_remains_starting_price(catalog):
    from app import owned_catalog as oc
    r=oc.lookup(car(year=2026,make="Honda",model="Civic",trim="",drivetrain="",fuel_type=""))
    assert r["original_msrp"]==24695 and r["original_msrp_confidence"]=="model_base"


@pytest.mark.parametrize("year,make,model,trim,drive,fuel,amount,confidence",[
    (2025,"Honda","CR-V","Hybrid Sport Touring AWD","AWD","Hybrid",40800,"verified"),
    (2024,"Honda","Civic Si","Sedan Manual","","Gasoline",29100,"verified"),
    (2025,"Mazda","Mazda3","2.5 S Preferred Sedan FWD Automatic","FWD","Gasoline",26540,"verified"),
    (2024,"Toyota","Camry","LE Automatic FWD","FWD","Gasoline",26420,"close"),
    (2024,"Toyota","Corolla","LE CVT","","Gasoline",22050,"verified"),
    (2022,"Nissan","Pathfinder","SL FWD","FWD","Gasoline",39590,"verified"),
    (2024,"Kia","Sportage","Plug-In Hybrid X-Line Prestige AWD","AWD","Plug-in hybrid",43990,"verified"),
    (2024,"Jeep","Wrangler","Unlimited Sahara 4xe","","Plug-in hybrid",56845,"verified"),
    (2022,"Jeep","Gladiator","Rubicon","","",49110,"close"),
    (2023,"Dodge","Hornet","GT Plus AWD","AWD","Gasoline",35735,"close"),
    (2024,"BMW","3 Series","330i RWD","RWD","Gasoline",44500,"close"),
])
def test_screenshot_revision5(catalog,year,make,model,trim,drive,fuel,amount,confidence):
    from app import owned_catalog as oc
    result=oc.lookup(car(year=year,make=make,model=model,trim=trim,drivetrain=drive,fuel_type=fuel))
    assert result["original_msrp"]==amount
    assert result["original_msrp_confidence"]==confidence

def test_revision5_seed_contains_revision4(catalog):
    from app import owned_catalog as oc
    assert oc.stats()>=512


@pytest.mark.parametrize("year,make,model,trim,drive,fuel,amount,confidence",[
    (2024,"Jeep","Wrangler","Unlimited Willys 4xe","4WD","Plug-in hybrid",54735,"verified"),
    (2024,"Jeep","Wrangler","Unlimited Rubicon X 4xe","4WD","Plug-in hybrid",69085,"verified"),
    (2025,"Jeep","Wrangler","Unlimited Willys 4xe","4WD","Plug-in hybrid",55435,"close"),
    (2024,"Cadillac","XT4","Premium Luxury AWD","AWD","Gasoline",43995,"close"),
    (2022,"Chrysler","Pacifica","Touring L AWD","AWD","Gasoline",44120,"close"),
    (2024,"Chrysler","Pacifica","Touring L FWD","FWD","Gasoline",41805,"close"),
    (2025,"Nissan","Pathfinder","SL FWD","FWD","Gasoline",43260,"verified"),
    (2026,"Nissan","Pathfinder","Rock Creek 4WD","4WD","Gasoline",45090,"verified"),
    (2023,"Subaru","Crosstrek","Sport","AWD","Gasoline",27995,"verified"),
    (2023,"Volkswagen","Jetta","SEL","FWD","Gasoline",28385,"close"),
    (2025,"Lexus","NX","350h Premium","AWD","Hybrid",46850,"verified"),
])
def test_catalog_revision6(catalog,year,make,model,trim,drive,fuel,amount,confidence):
    from app import owned_catalog as oc
    result=oc.lookup(car(year=year,make=make,model=model,trim=trim,drivetrain=drive,fuel_type=fuel))
    assert result["original_msrp"]==amount
    assert result["original_msrp_confidence"]==confidence

def test_catalog_revision6_count(catalog):
    from app import owned_catalog as oc
    assert oc.stats()>=655


def test_owned_catalog_model_cache_invalidation(catalog):
    from app import owned_catalog as oc
    import csv,io
    v=car(year=2025,make="Honda",model="Accord",trim="SE",drivetrain="FWD",fuel_type="Gasoline")
    oc.ensure()
    oc._model_rows.cache_clear()
    first=oc.lookup(v)
    before=oc._model_rows.cache_info()
    assert oc.lookup(v)==first
    assert oc._model_rows.cache_info().hits==before.hits+1
    data=list(csv.reader(io.StringIO(oc.SEED.read_text(encoding="utf-8"))))
    revision=str(int(data[1][0])+1)
    for row in data[1:]:
        row[0]=revision
        if row[1:6]==["2025","Honda","Accord","SE","FWD"]: row[7]="30561"
    out=io.StringIO();csv.writer(out).writerows(data)
    assert oc.install(out.getvalue().encode())
    assert oc.lookup(v)["original_msrp"]==30561
    assert oc._model_rows.cache_info().maxsize==256

def test_photo_cache_is_bounded(monkeypatch):
    from desktop_app import AsyncPhoto as P
    monkeypatch.setattr(P,"_bytes_cache",{})
    monkeypatch.setattr(P,"_cache_order",[])
    monkeypatch.setattr(P,"_cache_bytes",0)
    monkeypatch.setattr(P,"_max_cache_bytes",100)
    for i in range(10): P._remember((str(i),250,138),b"x"*30)
    assert len(P._bytes_cache)==3 and P._cache_bytes==90
    P._remember(("9",250,138),b"y"*20)
    assert P._cache_bytes==80

def test_crosstrek_plugin_catalog(catalog):
    from app import owned_catalog as oc
    assert oc.stats()>=655
    r=oc.lookup(car(year=2023,make="Subaru",model="Crosstrek",trim="Plug-in Hybrid",drivetrain="AWD",fuel_type="Plug-in hybrid"))
    assert r["original_msrp"]==36845


def test_oem_audit_snapshot_rows(catalog):
    from app import owned_catalog as oc
    import csv,io
    rows=list(csv.DictReader(io.StringIO(oc.SEED.read_text(encoding="utf-8"))))
    audited=[r for r in rows if r["note"].startswith("OEM audited ")]
    assert len(audited)>=78
    assert all(r["published_date"] and r["destination"]=="excluded" for r in audited)
    assert oc.stats()==len(rows)

@pytest.mark.parametrize("trim,amount",[("Sport S",49995),("Sahara",56845),("Rubicon",60585),("High Altitude",66995)])
def test_wrangler_launch_audit(catalog,trim,amount):
    from app import owned_catalog as oc
    result=oc.lookup(car(year=2024,make="Jeep",model="Wrangler",trim=f"Unlimited {trim} 4xe",drivetrain="4WD",fuel_type="Plug-in hybrid"))
    assert result["original_msrp"]==amount and result["original_msrp_confidence"]=="verified"
    assert result["original_msrp_source"].startswith("CarScout / OEM audited r")

def test_audited_price_replaces_old_owned_cache(catalog):
    from app import owned_catalog as oc
    from app.providers.price_reference import apply_reference
    v=car(year=2023,make="Honda",model="Civic",trim="Sport",fuel_type="Gasoline",original_msrp=25350,original_msrp_confidence="verified",original_msrp_source="CarScout / published MSRP")
    apply_reference(v,oc.lookup(v))
    assert v.original_msrp==24650
    v.original_msrp=26000; v.original_msrp_source="Independent manufacturer sticker"
    apply_reference(v,oc.lookup(v))
    assert v.original_msrp==26000


def test_click_sort_numeric_missing_last():
    from desktop_app import sorted_vehicle_rows
    a=car(id="a",price=9000,mileage=70000,original_msrp=20000,original_msrp_confidence="verified")
    b=car(id="b",price=25000,mileage=9000,original_msrp=40000,original_msrp_confidence="verified")
    c=car(id="c",price=12000,mileage=30000,original_msrp=None)
    rows=[(v,score(v,SearchFilters())) for v in (a,b,c)]
    assert [v.id for v,_ in sorted_vehicle_rows(rows,"price")]==["a","c","b"]
    assert [v.id for v,_ in sorted_vehicle_rows(rows,"mileage",True)]==["a","c","b"]
    assert [v.id for v,_ in sorted_vehicle_rows(rows,"original_msrp",True)]==["b","a","c"]
    assert [v.id for v,_ in sorted_vehicle_rows(rows,"original_msrp")]==["a","b","c"]

def test_historical_value_is_estimate():
    from app.scoring import deal_value_label
    from types import SimpleNamespace
    b=SimpleNamespace(excluded=False,recommendation="VERIFY HISTORY",repair_high=0)
    v=car(year=2022,price=18000,mileage=30000,original_msrp=35000,original_msrp_confidence="verified")
    assert deal_value_label(v,b)=="Est. Good"
    v.original_msrp_confidence="model_base"
    assert deal_value_label(v,b)=="Unverified"
    b.recommendation="HISTORY CONFLICT"
    assert deal_value_label(v,b)=="Poor"

@pytest.mark.parametrize("year,make,model,trim,drive,fuel,amount",[
    (2023,"Subaru","Crosstrek","2.5i Sport CVT","AWD","Gasoline",27995),
    (2025,"Toyota","Camry","LE","FWD","Hybrid",28400),
    (2025,"Chevrolet","Equinox","LT with 1LT FWD","FWD","Gasoline",28600),
    (2024,"BMW","X3","sDrive30i RWD","RWD","Gasoline",46900),
    (2022,"BMW","4 Series","430i Coupe RWD","RWD","Gasoline",45800),
    (2021,"Audi","Q3","S line Premium","AWD","Gasoline",36000),
    (2023,"Jeep","Wrangler","Unlimited Rubicon 4xe","4WD","Plug-in hybrid",60585),
    (2022,"Buick","Encore","Preferred AWD","AWD","Gasoline",26720),
    (2023,"MINI","Convertible","John Cooper Works","FWD","Gasoline",38900),
    (2024,"Dodge","Hornet","R/T Plus EAWD","AWD","Plug-in hybrid",46400),
])
def test_revision9_screenshot_coverage(catalog,year,make,model,trim,drive,fuel,amount):
    from app import owned_catalog as oc
    assert oc.lookup(car(year=year,make=make,model=model,trim=trim,drivetrain=drive,fuel_type=fuel))["original_msrp"]==amount


def test_unknown_display_is_dash():
    from desktop_app import state_text, displayed_value, displayable_msrp, sorted_vehicle_rows
    from types import SimpleNamespace
    b=SimpleNamespace(excluded=False,recommendation="VERIFY HISTORY",repair_high=0)
    v=car(year=2022,price=18000,mileage=30000,original_msrp=35000,original_msrp_confidence="verified")
    assert displayed_value(v,b)=="-"
    v.original_msrp_confidence="unknown"
    assert displayed_value(v,b)=="-"
    assert displayable_msrp(35000,"unknown") is None
    assert displayable_msrp(None,"verified") is None
    assert displayable_msrp(35000,"close")==35000
    assert displayable_msrp(35000,"model_base")==35000
    assert state_text("Unverified")=="-" and state_text(None)=="-"
    assert state_text(False)=="No" and state_text(0)=="0"
    other=car(id="known",original_msrp=20000,original_msrp_confidence="verified")
    for reverse in (False,True):
        assert sorted_vehicle_rows([(v,b),(other,b)],"original_msrp",reverse)[0][0].id=="known"



# ---------------------------------------------------------------------------
# v0.39 — identity coverage, saved-table sorting, reference cache, discovery bound
# ---------------------------------------------------------------------------

def test_identity_coverage_floors():
    from app.vehicle_identity import MODEL_FAMILIES, DISCONTINUED_MODEL_END_YEAR
    assert len(MODEL_FAMILIES) >= 58
    assert sum(len(v) for v in MODEL_FAMILIES.values()) >= 600
    assert len(DISCONTINUED_MODEL_END_YEAR) >= 55
    assert all(isinstance(v, tuple) and v for v in MODEL_FAMILIES.values())


@pytest.mark.parametrize("title,expected", [
    ("2021 Kia Rio S", (2021, "Kia", "Rio", "S")),
    ("2019 Nissan Rogue Sport SV", (2019, "Nissan", "Rogue Sport", "SV")),
    ("2018 Volkswagen Golf SportWagen SE", (2018, "Volkswagen", "Golf SportWagen", "SE")),
    ("2019 Fiat 500X Trekking", (2019, "Fiat", "500X", "Trekking")),
    ("2016 Honda CR-Z EX", (2016, "Honda", "CR-Z", "EX")),
    ("2020 Toyota C-HR LE", (2020, "Toyota", "C-HR", "LE")),
    ("2017 Hyundai Ioniq Hybrid SEL", (2017, "Hyundai", "Ioniq", "Hybrid SEL")),
    ("2022 Mitsubishi Mirage G4 ES", (2022, "Mitsubishi", "Mirage G4", "ES")),
    ("2017 Chrysler Town & Country Touring", (2017, "Chrysler", "Town & Country", "Touring")),
])
def test_new_model_families_split(title, expected):
    assert split_vehicle_title(title) == expected


def test_make_aliases_are_canonical():
    from app.vehicle_identity import canonical_make
    assert canonical_make("Chevy") == "Chevrolet"
    assert canonical_make("VW") == "Volkswagen"
    assert canonical_make("Mercedes") == "Mercedes-Benz"
    assert canonical_make("Fiat") == "Fiat"


def test_new_lifecycle_entries():
    from app.vehicle_identity import is_known_discontinued
    assert is_known_discontinued("Kia", "Rio", YEAR)[0]
    assert is_known_discontinued("Honda", "Fit", YEAR)[0]
    assert is_known_discontinued("Toyota", "C-HR", YEAR)[0]
    assert not is_known_discontinued("Honda", "Civic", YEAR)[0]
    assert not is_known_discontinued("Kia", "K5", YEAR)[0]


def test_new_model_classification():
    from app.vehicle_options import body_style, fuel_type
    assert body_style(car(make="Volkswagen", model="Golf SportWagen", trim="SE")) == "Wagon"
    assert body_style(car(make="Fiat", model="500X", trim="")) == "SUV / Crossover"
    assert fuel_type(car(make="Fiat", model="500e", trim="")) == "Electric"
    # An unidentified body style must not be guessed for an explicit filter.
    assert body_style(car(make="Kia", model="Rio", trim="LX")) == ""


def test_saved_rows_sort_with_missing_last():
    from desktop_app import sorted_saved_rows
    a = car(id="a", price=9000, mileage=70000, dealer="Alpha Motors")
    b = car(id="b", price=25000, mileage=9000, dealer="")
    c = car(id="c", price=12000, mileage=30000, dealer="Charlie Cars")
    rows = [(a, score(a, SearchFilters())), (b, score(b, SearchFilters())), (c, score(c, SearchFilters()))]
    assert [v.id for v, _b in sorted_saved_rows(rows, "price")] == ["a", "c", "b"]
    assert [v.id for v, _b in sorted_saved_rows(rows, "price", True)] == ["b", "c", "a"]
    assert [v.id for v, _b in sorted_saved_rows(rows, "mileage", True)] == ["a", "c", "b"]
    # A missing dealer stays at the bottom in both directions.
    assert [v.id for v, _b in sorted_saved_rows(rows, "dealer")][-1] == "b"
    assert [v.id for v, _b in sorted_saved_rows(rows, "dealer", True)][-1] == "b"
    assert sorted_saved_rows(rows, "unknown-column") == rows


def test_reference_cache_invalidated_by_writes(catalog):
    store.init()
    store.clear_reference_cache()
    assert store.get_vehicle_reference("cache|probe") is None
    store.set_vehicle_reference("cache|probe", {"original_msrp": 20000})
    assert store.get_vehicle_reference("cache|probe")["original_msrp"] == 20000
    store.set_vehicle_reference("cache|probe", {"original_msrp": 21000})
    assert store.get_vehicle_reference("cache|probe")["original_msrp"] == 21000
    store.clear_reference_cache()
    assert store.get_vehicle_reference("cache|probe")["original_msrp"] == 21000


def test_reference_cache_is_bounded(catalog):
    store.init()
    store.clear_reference_cache()
    for i in range(store._REF_CACHE_LIMIT + 40):
        store._REF_CACHE[(f"k{i}", 3650)] = (0.0, None)
    store.get_vehicle_reference("trigger")
    assert len(store._REF_CACHE) <= store._REF_CACHE_LIMIT


def test_discovery_candidates_are_bounded():
    from app.providers.live import WebDiscoveryProvider

    class _Result:
        mode = "requests"
        final_url = ""

        def __init__(self, html):
            self.html = html

    links = "".join(
        f'<li class="b_algo"><h2><a href="https://dealer{i}.example.com/used-vehicle-{i}">x</a></h2></li>'
        for i in range(40)
    )

    class _Fetcher:
        def fetch(self, url, **kwargs):
            return _Result(f"<html><body><ul>{links}</ul></body></html>")

    provider = WebDiscoveryProvider()
    provider.fetcher = _Fetcher()
    urls = provider._discover(SearchFilters(location="Las Vegas, NV"))
    assert len(urls) == WebDiscoveryProvider.MAX_CANDIDATES
    assert len(set(urls)) == len(urls)



def test_owned_catalog_raw_update_needs_no_token(catalog, monkeypatch):
    """Catalog data updates without the app EXE and without a personal token."""
    from app import owned_catalog as oc
    import csv
    import io
    oc.ensure()
    rows = list(csv.reader(io.StringIO(oc.SEED.read_text(encoding="utf-8"))))
    revision = str(int(rows[1][0]) + 1)
    for row in rows[1:]:
        row[0] = revision
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    data = out.getvalue().encode()
    calls = []

    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            return [data]

    def get(url, **kwargs):
        calls.append(url)
        assert "raw.githubusercontent.com" in url
        assert "Authorization" not in (kwargs.get("headers") or {})
        return Response()

    monkeypatch.setattr(oc.requests, "get", get)
    assert oc.sync("")
    assert len(calls) == 1
    assert oc.stats() == len(rows) - 1


def test_owned_catalog_raw_failure_keeps_previous_data(catalog, monkeypatch):
    from app import owned_catalog as oc
    oc.ensure()
    before = oc.stats()

    def get(url, **kwargs):
        raise oc.requests.ConnectionError("network down")

    monkeypatch.setattr(oc.requests, "get", get)
    # Both the raw and authenticated paths fail, so the failure surfaces to the UI
    # (which reports it) while the previously installed catalog stays intact.
    with pytest.raises(oc.requests.RequestException):
        oc.sync("")
    assert oc.stats() == before



def test_lifecycle_keys_use_lookup_normalization():
    """Lifecycle lookups normalize the model, so stored keys must be normalized too."""
    from app.vehicle_identity import DISCONTINUED_MODEL_END_YEAR, _norm
    for make, model in DISCONTINUED_MODEL_END_YEAR:
        assert (make, model) == (_norm(make), _norm(model)), (make, model)



def test_retry_cooldown_memo_follows_writes(catalog):
    store.init()
    store.clear_reference_cache()
    key = "memo|configuration"
    assert store.research_component_retry_allowed(key, "original")
    store.set_research_component(key, "original", "not_found", "sources blocked", retry_hours=6)
    # The write invalidates the memo immediately, not after its TTL.
    assert not store.research_component_retry_allowed(key, "original")
    assert not store.research_component_retry_allowed(key, "original")
    store.set_research_component(key, "original", "resolved")
    assert not store.research_component_retry_allowed(key, "original")
    # Research work itself still re-reads the real row before running.
    assert store.get_research_component(key, "original")["status"] == "resolved"
    store.clear_research_components(key)
    assert store.research_component_retry_allowed(key, "original")



def test_corrupt_settings_and_saved_rows_keep_user_state(catalog):
    """A single unreadable row must not hide the saved library or break startup."""
    store.init()
    store.set_setting("theme", "dark")
    with store.conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", ("legacy_location", "Las Vegas, NV"))
        c.execute("INSERT INTO saved_cars(id,payload) VALUES(?,?)", ("broken-row", "{not json"))
    store.save_car(car(id="readable").model_dump())
    assert store.get_setting("theme") == "dark"
    assert store.get_setting("legacy_location") == "Las Vegas, NV"
    assert store.get_setting("missing-setting", 7) == 7
    assert {x.get("id") for x in store.list_saved()} == {"readable"}


def test_first_run_find_flow_windows(catalog, monkeypatch):
    import sys
    if sys.platform!="win32": pytest.skip("Windows GUI validation")
    import desktop_app
    from desktop_app import CarScoutApp
    app=CarScoutApp()
    try:
        monkeypatch.setattr(app,"ensure_price_reference",lambda *a,**k:None)
        monkeypatch.setattr(app,"_schedule_price_references",lambda *a,**k:None)
        monkeypatch.setattr(desktop_app.messagebox,"showerror",
                            lambda *a,**k:pytest.fail("First-run search validation should be inline"))
        app.geometry("1180x700"); app.update_idletasks()
        # Hosted Windows may not map the root to a desktop; assert Tk's actual
        # layout managers and geometry rather than OS window visibility.
        assert app.location_entry.winfo_manager()=="grid"
        assert app.location_entry.grid_info()["row"]==app.search_button.grid_info()["row"]
        assert app.location_entry.winfo_reqwidth()>100
        assert app.search_button.cget("text")=="Search cars"
        assert app.location_entry.master is app.search_button.master
        assert not app.more_filters.winfo_manager()
        assert "New search" in app.results_table.empty_label.cget("text")
        assert not app.selection_panel.preview_body.winfo_manager()
        app.run_search()
        assert "Enter a city and state" in app.search_feedback.get()
        app.location_var.set("Las Vegas, NV")
        assert app.search_feedback.get()==""
        app.no_structural_var.set(True)
        assert "1 active" in app.more_filters_button.cget("text")
        app._toggle_more_filters()
        assert app.more_filters.winfo_manager()
        app._toggle_more_filters()
        app.show_settings()
        app.show_find()
        assert app.location_var.get()=="Las Vegas, NV"
        assert not app.more_filters.winfo_manager()
        assert "1 active" in app.more_filters_button.cget("text")

        # Importing should not submit a background search, even on a blank profile.
        def forbid_search():
            pytest.fail("Import must not trigger a dealership inventory search")
        app.run_search=forbid_search
        app.reset_filters()
        app.location_var.set("")
        class Popup:
            def destroy(self): pass
        v=car(price=12_000,mileage=45_000)
        app._finish_import(Popup(),v)
        app.update_idletasks()
        assert app.results_table.selected_row()[0].id==v.id
        assert not app.results_table.empty_label.winfo_manager()
        assert app.selection_panel.preview_body.winfo_manager()=="pack"
        assert app.selection_panel.deal_btn.winfo_manager()=="grid"
        assert "unavailable" in app.results_table.hint_label.cget("text")

        assert app.nav_marketplace.winfo_manager()=="pack"
        assert app.nav_marketplace.cget("text")=="Facebook Marketplace"
        app.nav_marketplace.invoke()
        app.update_idletasks()
        marketplace_window = app._marketplace_panel.winfo_toplevel()
        assert any(
            button.cget("text")=="Set up browser auto-detect"
            for row in marketplace_window.winfo_children()
            for button in row.winfo_children()
            if isinstance(button, desktop_app.ttk.Button)
        )
        assert app._marketplace_panel.winfo_toplevel() is not app
        assert not app._marketplace_panel._marketplace_review_tree.winfo_manager()
        app._marketplace_panel.winfo_toplevel().destroy()

        # A detected link without readable details offers review without opening or importing anything.
        from app import browser_bridge
        class FakeBridge:
            def __init__(self, key, callback):
                self.callback = callback
            def close(self): pass
        monkeypatch.setattr(browser_bridge, "BrowserBridge", FakeBridge)
        assert app._start_browser_bridge("a"*32)
        url = "https://www.facebook.com/marketplace/item/456/"
        app._browser_bridge.callback(url)
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        assert app.nav_browser_notice.winfo_manager() == "pack"
        assert not app._marketplace_panel.winfo_exists()
        before = list(app.imported)
        app.nav_browser_dismiss.invoke()
        assert not app.nav_browser_notice.winfo_manager()
        assert not app._marketplace_panel.winfo_exists()
        assert app.imported == before
        # A detected listing with details opens the filled form; nothing imports until Add listing.
        text = ("2020 Toyota Camry\nUS$ 18,000\n4 weeks ago · Las Vegas, NV\n"
                "Driven 50,000 miles\nSeller's description\nActual price $18k. Clean title.")
        app._browser_bridge.callback(url, text)
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        fields = app._marketplace_panel._marketplace_fields
        assert fields["url"].get() == url
        assert fields["title"].get() == "2020 Toyota Camry"
        assert fields["price"].get() == "18000"
        assert fields["miles"].get() == "50000"
        assert (fields["city"].get(), fields["state"].get()) == ("Las Vegas", "NV")
        assert app._marketplace_panel._marketplace_description.get("1.0", "end-1c") == "Actual price $18k. Clean title."
        assert app.imported == before
        assert not app.nav_browser_notice.winfo_manager()
        # An unsaved draft is not replaced automatically: the notice stays for explicit review.
        other = "https://www.facebook.com/marketplace/item/789/"
        app._browser_bridge.callback(other, text.replace("Camry", "Accord"))
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        assert fields["url"].get() == url
        assert app.nav_browser_notice.winfo_manager() == "pack"
        app.nav_browser_dismiss.invoke()
        app._marketplace_panel.winfo_toplevel().destroy()
    finally:
        app._on_close()


def test_browser_listing_draft_protection_windows(catalog, monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows GUI validation")
    import desktop_app
    from desktop_app import CarScoutApp

    app = CarScoutApp()
    try:
        monkeypatch.setattr(app, "ensure_price_reference", lambda *a, **k: None)
        monkeypatch.setattr(app, "_schedule_price_references", lambda *a, **k: None)
        from app import browser_bridge

        class FakeBridge:
            def __init__(self, key, callback):
                self.callback = callback

            def close(self):
                pass

        monkeypatch.setattr(browser_bridge, "BrowserBridge", FakeBridge)
        assert app._start_browser_bridge("a" * 32)

        app.open_marketplace()
        app.update_idletasks()
        panel = app._marketplace_panel
        fields = panel._marketplace_fields

        url = "https://www.facebook.com/marketplace/item/100/"
        text = (
            "2020 Toyota Camry\nUS$ 18,000\n4 weeks ago · Las Vegas, NV\n"
            "Driven 50,000 miles\nSeller's description\nActual price $18k. Clean title."
        )
        other_url = "https://www.facebook.com/marketplace/item/200/"
        other_text = text.replace("Toyota Camry", "Honda Accord").replace("100", "200")

        # A detected listing with readable details opens and fills the form.
        app._browser_bridge.callback(url, text)
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        assert fields["url"].get() == url
        assert fields["title"].get() == "2020 Toyota Camry"
        assert fields["price"].get() == "18000"
        assert fields["miles"].get() == "50000"
        assert (fields["city"].get(), fields["state"].get()) == ("Las Vegas", "NV")
        assert panel._marketplace_description.get("1.0", "end-1c") == "Actual price $18k. Clean title."
        assert not app.nav_browser_notice.winfo_manager()

        # Make the form an unsaved draft for the first listing.
        fields["title"].delete(0, "end")
        fields["title"].insert(0, "Draft car")
        panel._marketplace_description.delete("1.0", "end")
        panel._marketplace_description.insert("1.0", "Draft note")
        assert any(field.get().strip() for k, field in fields.items() if k != "url")
        assert panel._marketplace_description.get("1.0", "end-1c").strip()

        # A different detected listing does not replace the unsaved draft.
        app._browser_bridge.callback(other_url, other_text)
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        assert fields["url"].get() == url
        assert fields["title"].get() == "Draft car"
        assert panel._marketplace_description.get("1.0", "end-1c") == "Draft note"
        assert app.nav_browser_notice.winfo_manager() == "pack"

        # Re-detecting the same listing dismisses the notice and keeps the draft.
        app._browser_bridge.callback(url, text)
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        assert not app.nav_browser_notice.winfo_manager()
        assert fields["url"].get() == url
        assert fields["title"].get() == "Draft car"

        # The manual Review action asks before replacing a different draft.
        app._browser_listing_url = other_url
        app._browser_listing_text = other_text
        monkeypatch.setattr(desktop_app.messagebox, "askyesno", lambda *a, **k: False)
        app._review_browser_listing()
        assert fields["url"].get() == url
        assert fields["title"].get() == "Draft car"
        assert app._browser_listing_url == other_url

        monkeypatch.setattr(desktop_app.messagebox, "askyesno", lambda *a, **k: True)
        app._review_browser_listing()
        assert fields["url"].get() == other_url
        assert fields["title"].get() == "2020 Honda Accord"
        assert app._browser_listing_url is None
        assert not app.nav_browser_notice.winfo_manager()

        # Dismiss leaves the draft and imported list unchanged.
        app._browser_listing_url = "https://www.facebook.com/marketplace/item/300/"
        app._browser_listing_text = ""
        app._browser_bridge.callback(app._browser_listing_url, "")
        app.after_cancel(app._poll_after_id)
        app._poll_ui_events()
        assert app.nav_browser_notice.winfo_manager() == "pack"
        before_imported = list(app.imported)
        app.nav_browser_dismiss.invoke()
        assert not app.nav_browser_notice.winfo_manager()
        assert fields["url"].get() == other_url
        assert app.imported == before_imported
    finally:
        app._on_close()

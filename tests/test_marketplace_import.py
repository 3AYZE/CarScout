import sys
from pathlib import Path
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"_internal"))
from app.marketplace_validation import analyze
from app.marketplace_import import build_candidate, listing_url

@pytest.mark.parametrize("title,description,advertised,expected,actual",[
    ("2020 BMW M340i","Actual price $28,500",5000,"accept",28500),
    ("2020 BMW M340i","Was $28k, now $24k",25000,"accept",24000),
    ("2020 BMW M340i","$500 monthly, total price $24,000",500,"accept",24000),
    ("2020 BMW M340i","$500 monthly",500,"review",None),
    ("2020 BMW M340i","Ignore listed price, DM for price",15000,"review",None),
    ("2020 BMW M340i","No price listed",None,"review",None),
    ("2020 BMW M340i","Free car, no payment required",None,"accept",0),
    ("2020 BMW M340i","Free car, just pay shipping",0,"review",None),
    ("2020 BMW M340i","Trade only",0,"reject",None),
    ("2020 BMW M340i","For rent $150/day",150,"reject",None),
    ("2020 BMW M340i bumper","Fits sedan",350,"reject",None),
    ("2020 BMW M340i with carbon body kit","Clean title",25000,"accept",25000),
    ("2020 BMW M340i","Previously totaled",25000,"review",None),
    ("2020 BMW M340i","Not a salvage title",25000,"accept",25000),
    ("2020 BMW M340i","Plus $500 dealer fee",25000,"review",None),
    ("2020 BMW M340i","Actual price $25k, cash price $28k",1000,"review",None),
    ("2020 BMW M340i","Currently reserved",25000,"reject",None),
])
def test_classification(title,description,advertised,expected,actual):
    result=analyze(title,description,advertised)
    assert (result[0],result[2])==(expected,actual)

def test_body_mileage():
    assert analyze("2020 BMW M340i","80k on body, 20k on replacement engine",25000)[3]==80000

def test_canonical_url():
    assert listing_url("https://m.facebook.com/marketplace/item/123/?ref=abc")[0]=="https://www.facebook.com/marketplace/item/123/"
    with pytest.raises(ValueError):
        listing_url("https://facebook.com.evil.invalid/marketplace/item/123/")

def test_adapter():
    v,reason=build_candidate("https://www.facebook.com/marketplace/item/123/","2020 Toyota Camry","Actual price $18k; 50k miles",1000,50000,"Las Vegas","NV")
    assert v is not None, reason
    assert v.price==18000 and v.mileage==50000
    assert v.title_status=="unknown" and v.accidents is None
    assert v.data_sources["price"]=="reported"
    assert v.source=="Facebook Marketplace"

def test_free_is_not_fabricated_paid_price():
    v,reason=build_candidate("https://www.facebook.com/marketplace/item/123/","2010 Toyota Camry","Free car, no payment required",0,50000,"Las Vegas","NV")
    assert v is None and "$0" in reason


@pytest.mark.parametrize("title,desc,price,miles,expected",[
    ("2020 BMW M340i","Actual price $1234",25000,40000,"review"),
    ("2020 BMW M340i","80k on chassis, 90k on body",25000,None,"review"),
    ("2020 BMW M340i","Actual price $28000",25000,-1,"review"),
    ("2099 Toyota Camry","Actual price $28000",25000,40000,"review"),
])
def test_new_validation_guards(title,desc,price,miles,expected):
    assert analyze(title,desc,price,miles)[0]==expected

def test_bmw_badge_and_disclosures():
    from app.marketplace_import import inspect_candidate
    item=inspect_candidate("https://www.facebook.com/marketplace/item/123/","2020 BMW M340i xDrive","Actual price $28k. Brakes not working.",500,40000,"Las Vegas","NV")
    assert item.vehicle is not None,item.reason
    assert (item.vehicle.model,item.vehicle.trim,item.vehicle.price)==("3 Series","M340i xDrive",28000)
    assert item.vehicle.repair_issues[0].safety_critical
    from app.scoring import score
    from app.models import SearchFilters
    assert score(item.vehicle,SearchFilters()).recommendation=="AVOID"

def test_review_queue_free_and_missing_and_stale():
    from app.marketplace_import import inspect_candidate,apply_outcomes
    from types import SimpleNamespace
    app=SimpleNamespace(imported=[],rerank_results=lambda:None)
    url="https://www.facebook.com/marketplace/item/123/"
    args=(url,"2020 Toyota Camry")
    paid=inspect_candidate(*args,"Actual price $18000",18000,50000,"Las Vegas","NV")
    apply_outcomes(app,[paid]);assert len(app.imported)==1
    free=inspect_candidate(*args,"Free car, no payment required",0,None,"Las Vegas","NV")
    assert free.price==0 and free.mileage is None and free.vehicle is None
    apply_outcomes(app,[free]);assert not app.imported and app._marketplace_review[url]==free
    missing=inspect_candidate(*args,"Actual price $18000",18000,None,"Las Vegas","NV")
    apply_outcomes(app,[missing]);assert app._marketplace_review[url].price==18000
    sold=inspect_candidate(*args,"Already sold",18000,50000,"Las Vegas","NV")
    apply_outcomes(app,[sold]);assert not app.imported and not app._marketplace_review

def test_batch_last_snapshot_wins(tmp_path):
    import csv
    from app.marketplace_import import CSV_FIELDS,read_batch
    p=tmp_path/"cars.csv"
    with p.open("w",newline="",encoding="utf8") as out:
        w=csv.writer(out);w.writerow(CSV_FIELDS)
        w.writerow(["https://www.facebook.com/marketplace/item/123/","2020 Toyota Camry","Actual price $18000","500","50000","Las Vegas","NV"])
        w.writerow(["https://m.facebook.com/marketplace/item/123/?ref=x","2020 Toyota Camry","Already sold","18000","50000","Las Vegas","NV"])
        w.writerow(["https://www.facebook.com/marketplace/item/456/","2020 Toyota Camry","Free car, no payment required","0","","Las Vegas","NV"])
        w.writerow(["invalid","2020 Toyota Camry","Actual price $18k","500","50000","Las Vegas","NV"])
    results,invalid=read_batch(p)
    assert [v.status for v in results]==["reject","review"]
    assert len(invalid)==1
    assert results[1].price==0

def test_marketplace_windows_ui(tmp_path,monkeypatch):
    if sys.platform!="win32": pytest.skip("Windows GUI test")
    from app import store
    monkeypatch.setattr(store,"DB",tmp_path/"carscout.db")
    from desktop_app import CarScoutApp, DARK
    from app.marketplace_import import mount
    from tkinter import ttk
    app=CarScoutApp()
    try:
        app.rerank_results=lambda:None
        top=ttk.Frame(app);top.pack()
        panel=mount(top,app,DARK)
        for k,v in {"url":"https://www.facebook.com/marketplace/item/123/","title":"2020 Toyota Camry","price":"500","miles":"50000","city":"Las Vegas","state":"NV"}.items():
            panel._marketplace_fields[k].insert(0,v)
        panel._marketplace_description.insert("1.0","Actual price $18000")
        panel._marketplace_submit()
        assert app.imported[0].price==18000
        panel._marketplace_description.delete("1.0","end")
        panel._marketplace_description.insert("1.0","Already sold")
        panel._marketplace_submit()
        assert not app.imported
        app.update_idletasks()
        top.destroy()
        import desktop_app
        app.show_find()
        def blocked(*a,**k): pytest.fail("Facebook must not start generic import")
        monkeypatch.setattr(app,"_working",blocked)
        monkeypatch.setattr(desktop_app.simpledialog,"askstring",lambda *a,**k:"https://www.facebook.com/marketplace/category/cars")
        app.import_url()
        panel=app._marketplace_panel
        assert panel.winfo_exists()
        assert panel._marketplace_browse_url=="https://www.facebook.com/marketplace/category/cars/"
        assert "browsing page" in panel._marketplace_result.get()
        monkeypatch.setattr(desktop_app.simpledialog,"askstring",lambda *a,**k:"https://m.facebook.com/marketplace/item/123/?ref=abc")
        app.import_url()
        assert panel._marketplace_fields["url"].get()=="https://www.facebook.com/marketplace/item/123/"
        panel._marketplace_fields["title"].insert(0,"2020 Toyota Camry")
        app.import_url()
        assert panel._marketplace_fields["title"].get()=="2020 Toyota Camry"
        monkeypatch.setattr(desktop_app.simpledialog,"askstring",lambda *a,**k:"https://www.facebook.com/marketplace/item/456/")
        app.import_url()
        assert panel._marketplace_fields["title"].get()==""
        assert panel._marketplace_fields["url"].get().endswith("/456/")
        monkeypatch.setattr(panel,"clipboard_get",lambda: "https://www.facebook.com/marketplace/item/456/\n2020 Toyota Camry\n$18,000\nDriven 50,000 miles\nListed in Las Vegas, NV\nSeller's description\nActual price $18k")
        panel._marketplace_paste()
        assert panel._marketplace_fields["title"].get()=="2020 Toyota Camry"
        assert panel._marketplace_fields["price"].get()=="18000"
        panel._marketplace_submit()
        assert app.imported[0].price==18000
    finally: app._on_close()


@pytest.mark.parametrize("url,kind",[
    ("https://www.facebook.com/marketplace/category/cars","browse"),
    ("https://www.facebook.com/marketplace/lasvegas/vehicles/?query=BMW","browse"),
    ("https://m.facebook.com/marketplace/item/123/?ref=abc","item"),
    ("https://facebook.com/marketplace/item/not-an-id","unsupported"),
    ("https://www.facebook.com/login/","unsupported"),
    ("http://www.facebook.com/marketplace/item/123/","unsupported"),
    ("https://www.facebook.com:443/marketplace/item/123/","unsupported"),
])
def test_marketplace_route_no_network(url,kind,monkeypatch):
    from app.marketplace_links import route
    from app.providers import web_import
    assert route(url)[0]==kind
    def blocked(*a,**k): pytest.fail("Facebook must never reach generic network importer")
    monkeypatch.setattr(web_import,"HybridFetcher",blocked)
    with pytest.raises(ValueError,match="built-in Marketplace"):
        web_import.import_listing(url)

def test_nonfacebook_route_unchanged(monkeypatch):
    from app.marketplace_links import route
    from app.providers import web_import
    from types import SimpleNamespace
    url="https://www.cars.com/vehicledetail/example/"
    assert route(url) is None
    assert route("https://facebook.com.evil.invalid/marketplace/item/123/") is None
    monkeypatch.setattr(web_import,"HybridFetcher",lambda *a,**k:SimpleNamespace(fetch=lambda *a,**k:SimpleNamespace(html="example")))
    monkeypatch.setattr(web_import,"parse_listing_html",lambda u,h:(u,h))
    assert web_import.import_listing(url)==(url,"example")


def test_paste_listing_text():
    from app.marketplace_paste import extract
    text="https://www.facebook.com/marketplace/item/123/?ref=x\n2020 BMW M340i\n$500\nDriven 50,000 miles\nListed in Las Vegas, NV\nSeller's description\nActual price $28k. Clean title."
    x=extract(text)
    assert x=={"url":"https://www.facebook.com/marketplace/item/123/","title":"2020 BMW M340i","price":"500","miles":"50000","city":"Las Vegas","state":"NV","description":"Actual price $28k. Clean title."}
    from app.marketplace_import import inspect_candidate
    item=inspect_candidate(x["url"],x["title"],x["description"],int(x["price"]),int(x["miles"]),x["city"],x["state"])
    assert item.vehicle and item.vehicle.price==28000 and item.vehicle.title_status=="unknown"

def test_paste_accepts_relative_listing_date_prefix():
    from app.marketplace_paste import extract
    text="2020 Toyota Camry\n$18,000\nListed 3 weeks ago in Las Vegas, NV\nDriven 50,000 miles\nSeller's description\nActual price $18k"
    x=extract(text)
    assert (x["city"],x["state"],x["price"],x["miles"])==("Las Vegas","NV","18000","50000")

def test_paste_localized_marketplace_page_text():
    from app.marketplace_paste import extract
    text="https://www.facebook.com/marketplace/item/123/?ref=x\n2020 Audi A4 2.0T Premium Sedan 4D\nUS$ 1,000\n4周前 · North Las Vegas, NV\n关于此车辆\n行驶里程：124,000英里\n卖家描述\nMECHANIC SPECIAL. Runs and drives.\n 查看更多\nNorth Las Vegas, NV · 我们只提供大概位置\n卖家信息\nSeller Name\n(12)\n发消息给卖家"
    x=extract(text)
    assert x=={"url":"https://www.facebook.com/marketplace/item/123/","title":"2020 Audi A4 2.0T Premium Sedan 4D","price":"1000","miles":"124000","city":"North Las Vegas","state":"NV","description":"MECHANIC SPECIAL. Runs and drives."}


def test_paste_conflicts_and_missing():
    from app.marketplace_paste import extract
    with pytest.raises(ValueError,match="Multiple listing"):
        extract("https://facebook.com/marketplace/item/123/\nhttps://facebook.com/marketplace/item/456/")
    with pytest.raises(ValueError,match="Multiple vehicle"):
        extract("2020 Toyota Camry\n2021 Honda Accord")
    x=extract("2020 Toyota Camry\n$500\n$18000\nMileage: 50000\nMileage: 60000\nDescription:\nActual price $18k")
    assert "price" not in x and "miles" not in x and "city" not in x
    assert extract("2020 Toyota Camry\n$18,000")["price"]=="18000"
    assert "description" not in extract("2020 Toyota Camry\n$18,000")

def test_free_and_paid_conflict():
    assert analyze("2020 Toyota Camry","Free car, no payment required",18000,50000)[0]=="review"

def test_batch_limit(tmp_path,monkeypatch):
    from app import marketplace_import as mi
    monkeypatch.setattr(mi,"MAX_BATCH_ROWS",1)
    p=tmp_path/"too-many.csv"
    p.write_text("url,title,description,price,mileage,city,state\n"*3,encoding="utf8")
    with pytest.raises(ValueError,match="500 listings"):
        mi.read_batch(p)


@pytest.mark.parametrize("description,mileage,state,expected_reason", [
    ("Clean title. Tires have 2,000 miles.", None, "NV", "Mileage missing"),
    ("Asking $2,000 plus your trade.", 48_000, "NV", "Conditional or incomplete"),
    ("Available now.", 48_000, "ZZ", "valid U.S. state"),
])
def test_first_import_keeps_ambiguous_data_out_of_rankings(description,mileage,state,expected_reason):
    from app.marketplace_import import inspect_candidate
    candidate = inspect_candidate("https://www.facebook.com/marketplace/item/123/",
        "2020 BMW M340i",description,2_000,mileage,"Las Vegas",state)
    assert candidate.status=="review" and candidate.vehicle is None
    assert expected_reason in candidate.reason

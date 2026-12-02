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

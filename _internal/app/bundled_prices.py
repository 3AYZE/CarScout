"""Offline US base MSRP snapshots. Prices exclude destination/options/tax.
Sources are manufacturer releases, checked 2026-11-26. Not live dealer offers.
"""
from .vehicle_identity import normalize_model_trim, is_known_discontinued
from . import bulk_catalog
import re
from datetime import date

# Each table: year, make, model, source URL, (trim, drive, MSRP).
TABLES = [
# Published US launch MSRP, excluding destination and options.
(2024,'Honda','HR-V','https://hondanews.com/en-US/honda-automobiles/releases/release-0f1531ecbc582037dc308c097206f94d-2024-honda-hr-v-pricing-and-epa-ratings',[('LX','FWD',24100),('LX','AWD',25600),('Sport','FWD',25650),('Sport','AWD',27150),('EX-L','FWD',27650),('EX-L','AWD',29150)]),
(2025,'Kia','K5','https://www.kiamedia.com/us/en/media/pressreleases/22031/kia-america-announces-2025-k5-pricing',[('LXS','FWD',26990),('GT-Line','FWD',27990),('GT-Line','AWD',29590),('EX','FWD',34490),('GT','FWD',33090)]),
# Historical manufacturer-published base MSRP snapshots; not individual window stickers.
(2022,"Honda","Civic","https://hondanews.com/en-US/releases/release-f8bfb43dd94cc82c09a8314c0b022438-2022-honda-civic-sedan-pricing-and-epa-ratings",[("LX","FWD",21900),("Sport","FWD",23300),("EX","FWD",24900),("Touring","FWD",28500)]),
(2023,"Honda","Civic","https://hondanews.com/en-US/releases/release-debfb64d3442ca2ee1dfe9d9410067d0-2023-honda-civic-sedan-pricing-and-epa-ratings",[("LX","FWD",23750),("Sport","FWD",25350),("EX","FWD",26750),("Touring","FWD",30350)]),
(2024,"Honda","Civic","https://hondanews.com/en-US/releases/release-5003aaa39c009393f5d06d620f08fa05-2024-honda-civic-sedan-pricing-and-epa-ratings",[("LX","FWD",23950),("Sport","FWD",25550),("EX","FWD",26950),("Touring","FWD",30550)]),
(2022,"Honda","Civic Hatchback","https://hondanews.com/en-US/honda-automobiles/releases/release-0d5860f808ceb9825e662cfd5a015bd2-2022-honda-civic-hatchback-pricing-and-epa-ratings-50322",[("LX","FWD",23550),("Sport","FWD",24750),("EX-L","FWD",27250),("Sport Touring","FWD",30050)]),
(2023,"Honda","Civic Hatchback","https://hondanews.com/en-US/releases/release-debfb64d3442ca2ee1dfe9d941003433-2023-honda-civic-hatchback-pricing-and-epa-ratings",[("LX","FWD",24750),("Sport","FWD",26150),("EX-L","FWD",27900),("Sport Touring","FWD",31250)]),
(2024,"Honda","Civic Hatchback","https://hondanews.com/en-US/releases/2024-honda-civic-hatchback-pricing-and-epa-ratings",[("LX","FWD",24950),("Sport","FWD",26350),("EX-L","FWD",28650),("Sport Touring","FWD",31450)]),
(2022,"Honda","CR-V","https://hondanews.com/en-US/releases/release-f1f0e61e803f7a104b0113f1c7012a93-2022-honda-cr-v-pricing-and-epa-ratings",[("LX","FWD",25750),("LX","AWD",27250),("SE","FWD",26950),("SE","AWD",28450),("EX","FWD",28260),("EX","AWD",29760),("EX-L","FWD",30850),("EX-L","AWD",32350),("Touring","AWD",35550)]),
(2023,"Honda","CR-V","https://hondanews.com/en-US/honda-automobiles/releases/all-new-2023-honda-cr-v-begins-to-arrive-this-month-as-americas-favorite-suv-raises-the-bar-again",[("EX","FWD",31110),("EX","AWD",32610),("Sport Hybrid","FWD",32450),("Sport Hybrid","AWD",33950),("EX-L","FWD",33760),("EX-L","AWD",35260),("Sport Touring Hybrid","AWD",38600)]),
(2022,"Nissan","Sentra","https://usa.nissannews.com/en-US/releases/2022-nissan-sentra-adds-new-midnight-edition-package-pricing-starts-at-19510",[("S","FWD",19510),("SV","FWD",20570),("SR","FWD",22100)]),
(2023,"Nissan","Sentra","https://usa.nissannews.com/en-US/releases/2023-nissan-sentra-pricing-starts-at-20050?origin=channel-2729",[("S","FWD",20050),("SV","FWD",21270),("SR","FWD",22940)]),
(2024,"Nissan","Sentra","https://usa.nissannews.com/en-US/releases/refreshed-2024-nissan-sentra-pricing-starts-at-20630",[("S","FWD",20630),("SV","FWD",21560),("SR","FWD",23720)]),
(2027,'Toyota','Corolla','https://www.toyota.com/vehicles/corolla/2027',[('LE','FWD',23325)]),
(2025,'Toyota','Corolla Hatchback','https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2025/index.page',[('SE','FWD',23780),('Nightshade','FWD',24780),('XSE','FWD',27080)]),
(2026,'Toyota','Corolla Hatchback','https://prd.jsds.tms.aws.toyota.com/home/vehicles/corollahatchback/2026/index.page',[('SE','FWD',24580),('XSE','FWD',27575)]),
(2027,'Toyota','Corolla Hatchback','https://www.toyota.com/vehicles/corollahatchback/2027',[('SE','FWD',24780),('XSE','FWD',27875)]),
(2025,'Toyota','Corolla','https://prd.jsds.tms.aws.toyota.com/home/vehicles/corolla/2025/index.page',[('LE','FWD',22325),('SE','FWD',24765),('FX','FWD',26650),('XSE','FWD',28040)]),
(2026,'Toyota','Corolla','https://www.toyota.com/corolla/2026/',[('LE','FWD',23125),('SE','FWD',25565),('XSE','FWD',28840)]),

(2024,'Honda','CR-V','https://hondanews.com/en-US/releases/release-17db0ac392e05757a316a011940f6ced-2024-honda-cr-v-pricing-and-epa-ratings-nov2023-update', [('LX','FWD',29500),('LX','AWD',31000),('EX','FWD',32010),('EX','AWD',33510),('EX-L','FWD',34660),('EX-L','AWD',36160),('Sport Hybrid','FWD',33700),('Sport Hybrid','AWD',35200),('Sport-L Hybrid','FWD',36700),('Sport-L Hybrid','AWD',38200),('Sport Touring Hybrid','AWD',39850)]),
(2027,'Honda','CR-V','https://hondanews.com/en-US/honda-automobiles/releases/2027-honda-cr-v-pricing-and-epa-ratings', [('LX','FWD',31520),('LX','AWD',33020),('EX','FWD',33550),('EX','AWD',35050),('EX-L','FWD',35800),('EX-L','AWD',37300),('Sport Hybrid','FWD',36030),('Sport Hybrid','AWD',37530),('Sport-L Hybrid','FWD',39125),('Sport-L Hybrid','AWD',40625),('Sport Touring Hybrid','AWD',42950),('TrailSport Hybrid','AWD',39200)]),
(2025,'Nissan','Sentra','https://usa.nissannews.com/en-US/releases/2025-nissan-sentra-pricing-starts-at-21590',[('S','FWD',21590),('SV','FWD',22290),('SR','FWD',24590)]),
(2026,'Nissan','Sentra','https://usa.nissannews.com/en-US/releases/all-new-2026-nissan-sentra-offers-incredible-value-with-pricing-from-22600',[('S','FWD',22600),('SV','FWD',23370),('SR','FWD',25000),('SL','FWD',27990)]),
(2027,'Nissan','Sentra','https://usa.nissannews.com/en-US/releases/2027-nissan-sentra-priced-from-22990-adds-bold-new-midnight-edition-package',[('S','FWD',22990),('SV','FWD',23990),('SR','FWD',24990),('SL','FWD',27990)]),
(2024,'Acura','RDX','https://acuranews.com/en-US/releases/release-a463299e9046a088b84018a75805c4ac-2024-acura-rdx-pricing-and-epa-ratings-2',[('Base','AWD',44050),('Technology Package','AWD',46700),('A-Spec','AWD',49700),('Advance Package','AWD',51850),('A-Spec Advance Package','AWD',53850)]),
(2026,'Acura','RDX','https://www.acura.com/suvs/2026/rdx/pricing-and-specs',[('Base','AWD',45100),('Technology Package','AWD',47700),('A-Spec','AWD',50700),('Advance Package','AWD',52850),('A-Spec Advance Package','AWD',54850)]),
(2026,'Kia','K4','https://www.prnewswire.com/news-releases/kia-announces-pricing-for-2026-k4-compact-sedan-302648429.html',[('LX','FWD',22190),('LXS','FWD',23290),('EX','FWD',24390),('GT-Line','FWD',25390),('GT-Line Turbo','FWD',28290)]),
(2027,'Kia','K4','https://www.prnewswire.com/news-releases/kia-announces-pricing-for-2027-k4-sedan-and-k4-hatchback-302893820.html',[('LX','FWD',22390),('LXS','FWD',23590),('EX','FWD',24590),('GT-Line','FWD',25590),('GT-Line Turbo','FWD',28490)]),
(2025,'Nissan','Rogue','https://usa.nissannews.com/en-US/releases/2025-nissan-rogue-pricing-starts-at-29230',[('S','FWD',29230),('SV','FWD',30970),('SL','FWD',36090),('Platinum','FWD',39520),('S','AWD',30630),('SV','AWD',32370),('Rock Creek','AWD',35420),('SL','AWD',37490),('Platinum','AWD',40920)]),
(2027,'Nissan','Rogue','https://usa.nissannews.com/en-US/releases/2027-nissan-rogue-pricing',[('S','FWD',29690),('SV','FWD',30690),('Dark Armor','FWD',33540),('S','AWD',31090),('SV','AWD',32090),('Rock Creek','AWD',34590),('Dark Armor','AWD',34940),('Platinum','AWD',39790)]),
(2024,'Mazda','CX-5','https://news.mazdausa.com/2023-08-01-2024-Mazda-CX-5-Pricing-and-Packaging',[('2.5 S Select','AWD',29300),('2.5 S Preferred','AWD',30650),('2.5 S Carbon Edition','AWD',31950),('2.5 S Premium','AWD',33900),('2.5 S Premium Plus','AWD',36500),('2.5 Carbon Turbo','AWD',37000),('2.5 Turbo Premium','AWD',37800),('2.5 Turbo Signature','AWD',40600)]),
(2026,'Mazda','CX-5','https://news.mazdausa.com/2026-01-13-Mazda-Announces-Pricing-and-Packaging-for-All-New-2026-Mazda-CX-5',[('2.5 S','AWD',29990),('2.5 S Select','AWD',31990),('2.5 S Preferred','AWD',34250),('2.5 S Premium','AWD',36900),('2.5 S Premium Plus','AWD',38990)]),
]
def norm(s): return re.sub(r'[^a-z0-9]','',s.lower())
# Historical model-starting references only; no exact trim claim for these rows.
BASE_ONLY = {
 
 (2024,'ford','mustang'):(30920,'https://www.kbb.com/car-news/2024-ford-mustang-gets-price-increase-before-it-even-goes-on-sale/'),
 (2023,'audi','q5'):(44200,'https://www.iseecars.com/car/2023-audi-q5-price'),
 (2027,'volkswagen','jetta'):(23995,'https://www.vw.com/en/models/jetta.html'),
}
INDEX={(y,norm(m),norm(n)):(url,rows) for y,m,n,url,rows in TABLES}
def _legacy_lookup(v):
    make,model,trim=normalize_model_trim(v.make,v.model,v.trim)
    family=(norm(make),norm(model))
    if 'hatchback' in norm(trim) and family==('kia','k4'): return {}
    if family==('honda','crv') and v.year in (2023,2024):
        trim={'sport':'Sport Hybrid','sportl':'Sport-L Hybrid','sporttouring':'Sport Touring Hybrid'}.get(norm(trim),trim)
    def pick(rows,year,url):
        candidates=[bulk_catalog.record(year,make,model,tr,dr,amount,make,url,bulk_catalog.variant(model+' '+tr) or 'ice') for tr,dr,amount in rows]
        r,conf=bulk_catalog._choose([r for r in candidates if r],trim,v.drivetrain,model,v.fuel_type or v.engine)
        if not r: return None,'unknown'
        return (r[3],r[4].upper(),r[5]), 'verified' if conf=='close' else conf
    wanted=bulk_catalog.configuration_fuel(model,trim,v.fuel_type or v.engine)
    out={}
    if (v.year,*family) in INDEX:
        url,rows=INDEX[v.year,*family]; r,conf=pick(rows,v.year,url)
        if r: out.update(original_msrp=r[2],original_msrp_source=f'{make} published base MSRP ({v.year})',original_msrp_source_url=url,original_msrp_confidence=conf)
    elif (v.year,*family) in BASE_ONLY and wanted in ('','ice'):
        amount,url=BASE_ONLY[v.year,*family]; out.update(original_msrp=amount,original_msrp_source="Published starting MSRP",original_msrp_source_url=url,original_msrp_confidence="model_base")
    if not is_known_discontinued(make,model,date.today().year)[0]:
        years={y for y,m,n in INDEX if (m,n)==family and max(v.year,date.today().year-1)<=y<=date.today().year+1}
        if wanted in ('','ice'):
            years.update(y for y,m,n in BASE_ONLY if (m,n)==family and max(v.year,date.today().year-1)<=y<=date.today().year+1)
        choices=[]
        for y in sorted(years,reverse=True):
            if (y,*family) in INDEX:
                url,rows=INDEX[y,*family]; r,conf=pick(rows,y,url)
                if not r: continue
                candidate=dict(latest_model_year=y,latest_model_trim=f'{model} {r[0]} {r[1]}',latest_new_price=r[2],latest_new_price_source=f'{make} published base MSRP ({y})',latest_new_price_source_url=url,latest_new_price_confidence=conf,latest_model_match='close' if conf=='verified' else 'approximate')
            else:
                amount,url=BASE_ONLY[y,*family]; candidate=dict(latest_model_year=y,latest_model_trim=model,latest_new_price=amount,latest_new_price_source="Published starting MSRP",latest_new_price_source_url=url,latest_new_price_confidence="model_base",latest_model_match="approximate")
            choices.append(candidate)
        if choices:
            out.update(max(choices,key=lambda c:(bulk_catalog.PRICE_RANK.get(c['latest_new_price_confidence'],0),c['latest_model_year'])))
    if out: out.update(catalog_match='bundled_2026_11_v22',status='bundled',verified_date='2026-11-27')
    return out

def lookup(v):
    from . import owned_catalog
    try:
        return owned_catalog.lookup(v)
    except (OSError, ValueError, __import__("sqlite3").Error):
        # Keep the known legacy tables if a disk/seed problem prevents indexing.
        return _legacy_lookup(v)

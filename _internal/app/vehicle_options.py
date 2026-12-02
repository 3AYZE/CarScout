"""Local vehicle classification for explicit shopper filters.

Model-family rules are curated hints, not certified factory specifications.
Unknown data is never a positive match for a selected filter.
"""
import re
from .vehicle_identity import MODEL_FAMILIES, canonical_make, normalize_model_trim, known_models
from .bulk_catalog import configuration_fuel, drive

BODY_OPTIONS = ("Any","Sedan","SUV / Crossover","Truck","Coupe","Convertible","Hatchback","Wagon","Minivan","Van")
CATEGORY_OPTIONS = ("Any","Sports / Performance","Luxury","Family","Off-road","Economy")
FUEL_OPTIONS = ("Any","Gasoline","Diesel","Hybrid","Plug-in hybrid","Electric")
DRIVE_OPTIONS = ("Any","FWD","RWD","AWD","4WD")
TRANSMISSION_OPTIONS = ("Any","Automatic","Manual","CVT")
OPTION_FIELDS = ("body_style","vehicle_category","fuel_type","drivetrain","transmission")

def norm(s):
    return re.sub(r"[^a-z0-9]+"," ",str(s or "").casefold()).strip()

def _pairs(mapping):
    return {(norm(make),norm(model)) for make, models in mapping.items() for model in models.split("|")}

SPORTS = _pairs({
    "Toyota":"GR Corolla|GR86|86|GR Supra|Supra|MR2|Celica",
    "Honda":"Civic Type R|Civic Si|S2000|Prelude","Acura":"NSX|RSX",
    "Ford":"Mustang|Focus RS|Focus ST|Fiesta ST|Ranger Raptor|Bronco Raptor|F-150 Raptor",
    "Chevrolet":"Corvette|Camaro|SS","Dodge":"Challenger|Charger|Viper",
    "BMW":"M2|M3|M4|M5|M6|M8|Z3|Z4","Audi":"R8|TT RS|RS 3|RS 5|RS 6 Avant|RS 7|RS Q8|RS e-tron GT|S3|S4|S5|S6|S7|S8|SQ5|SQ7|SQ8",
    "Porsche":"911|718 Cayman|718 Boxster|Taycan","Nissan":"GT-R|370Z|350Z|Z",
    "Mazda":"MX-5 Miata|RX-7|RX-8|Mazdaspeed3","Subaru":"BRZ|WRX|WRX STI",
    "Hyundai":"Elantra N|Veloster N|Genesis Coupe","Cadillac":"CT4-V|CT5-V",
    "Lexus":"LC|RC","Mercedes-Benz":"AMG GT","Jaguar":"F-TYPE",
    "Maserati":"GranTurismo|GranCabrio|MC20","Lotus":"Emira|Evora|Elise|Exige",
    "Aston Martin":"DB11|DB12|DB9|DBS|Vantage|Vanquish","Pontiac":"GTO|Solstice|Firebird","Saturn":"Sky","Scion":"FR-S","Fiat":"124 Spider"
})
EXOTIC_SPORT = {norm(x) for x in ("Ferrari","Lamborghini","McLaren","Bugatti")}
LUXURY = {norm(x) for x in ("Acura","Alfa Romeo","Aston Martin","Audi","Bentley","BMW","Bugatti","Cadillac","Ferrari","Genesis","INFINITI","Jaguar","Land Rover","Lamborghini","Lexus","Lincoln","Lucid","Maserati","McLaren","Mercedes-Benz","Porsche","Rolls-Royce","Volvo")}
OFFROAD = _pairs({"Jeep":"Wrangler|Wrangler 4xe|Gladiator","Ford":"Bronco|Bronco Raptor|Ranger Raptor|F-150 Raptor","Toyota":"4Runner|Land Cruiser|FJ Cruiser","Land Rover":"Defender","GMC":"Hummer EV","Hummer":"H1|H2|H3","Nissan":"Xterra"})
ECONOMY = _pairs({"Toyota":"Corolla|Corolla Hybrid|Corolla Hatchback|Yaris|Matrix|Prius|Prius Prime","Honda":"Civic|Civic Hatchback|Fit","Nissan":"Sentra|Versa","Hyundai":"Accent|Elantra","Kia":"Rio|Forte|K4","Mitsubishi":"Mirage","Chevrolet":"Spark|Sonic|Cruze","Volkswagen":"Jetta|Golf","Ford":"Fiesta|Focus","Mazda":"Mazda3","Subaru":"Impreza","Fiat":"500"})
BODY = {kind:_pairs(mapping) for kind,mapping in {
    "SUV / Crossover":{"Toyota":"Corolla Cross|Corolla Cross Hybrid|RAV4|RAV4 Prime|Highlander|Grand Highlander|4Runner|Land Cruiser|Sequoia|Venza|Crown Signia|FJ Cruiser|bZ4X","Honda":"CR-V|HR-V|Pilot|Passport|Prologue|Element","Ford":"Bronco|Bronco Sport|Bronco Raptor|Escape|Edge|Explorer|Expedition|Mustang Mach-E","Chevrolet":"Trailblazer|Equinox|Traverse|Suburban|Tahoe|Trax|Blazer|Bolt EUV","Jeep":"Cherokee|Grand Cherokee|Grand Cherokee L|Wrangler|Wrangler 4xe|Compass|Renegade|Wagoneer|Grand Wagoneer","Mazda":"CX-30|CX-5|CX-50|CX-70|CX-90","Subaru":"Crosstrek|Forester|Ascent|Solterra","Hyundai":"Santa Fe|Tucson|Palisade|Venue|Kona|Ioniq 5|Ioniq 9","Kia":"Sportage|Sorento|Telluride|Seltos|EV6|EV9|Niro","Nissan":"Kicks|Rogue|Murano|Pathfinder|Armada|Ariya","Tesla":"Model X|Model Y","Porsche":"Macan|Cayenne","BMW":"X1|X2|X3|X4|X5|X6|X7|XM|iX","Audi":"Q3|Q4 e-tron|Q5|Q7|Q8|SQ5|SQ7|SQ8|RS Q8|e-tron","Mercedes-Benz":"GLA|GLB|GLC|GLE|GLS|EQB","Lexus":"RX|RZ|NX|UX|GX|LX","Acura":"RDX|MDX|ZDX","GMC":"Terrain|Acadia|Yukon","Buick":"Encore GX|Envista|Envision|Enclave","Cadillac":"XT4|XT5|XT6|Escalade|Lyriq|Optiq","Land Rover":"Range Rover|Range Rover Sport|Range Rover Velar|Range Rover Evoque|Discovery Sport|Discovery|Defender","Mitsubishi":"Outlander|Outlander Sport|Eclipse Cross","Volkswagen":"Atlas|Atlas Cross Sport|Taos|Tiguan|ID.4","Volvo":"XC40|XC60|XC90|EX30|EX40|EX90|C40 Recharge|EC40","Genesis":"GV60|GV70|GV80","Lamborghini":"Urus","Ferrari":"Purosangue","Bentley":"Bentayga","Rolls-Royce":"Cullinan","Aston Martin":"DBX","Maserati":"Levante|Grecale","Lincoln":"Corsair|Nautilus|Aviator|Navigator","Dodge":"Durango|Hornet|Journey","Rivian":"R1S","INFINITI":"QX50|QX55|QX60|QX80","Jaguar":"F-PACE|E-PACE|I-PACE","Alfa Romeo":"Stelvio|Tonale","Lucid":"Gravity","Fisker":"Ocean","Fiat":"500X|500L"},
    "Truck":{"Ford":"F-150|F-150 Lightning|F-150 Raptor|Ranger|Ranger Raptor|Maverick|Super Duty","Toyota":"Tacoma|Tundra","Chevrolet":"Silverado 1500|Silverado 2500HD|Silverado 3500HD|Silverado EV|Colorado","GMC":"Sierra 1500|Sierra 2500HD|Sierra 3500HD|Canyon","Ram":"1500|1500 Classic|2500|3500|Dakota","Nissan":"Frontier|Titan","Honda":"Ridgeline","Hyundai":"Santa Cruz","Jeep":"Gladiator","Tesla":"Cybertruck","Rivian":"R1T"},
    "Minivan":{"Toyota":"Sienna","Honda":"Odyssey","Kia":"Carnival|Sedona","Chrysler":"Pacifica|Voyager","Dodge":"Grand Caravan"},
    "Van":{"Ram":"ProMaster","Ford":"Transit|Transit Connect","Chevrolet":"Express","GMC":"Savana","Nissan":"NV200"},
    "Hatchback":{"Toyota":"Corolla Hatchback|GR Corolla|Prius|Prius Prime","Honda":"Civic Hatchback|Civic Type R|Fit","Volkswagen":"Golf|Golf GTI|Golf R","Kia":"K4 Hatchback|Soul","Hyundai":"Veloster|Veloster N","Nissan":"Leaf","Chevrolet":"Bolt EV|Spark","Mitsubishi":"Mirage","Fiat":"500"},
    "Wagon":{"Subaru":"Outback","Volvo":"V60|V90|V70","Audi":"RS 6 Avant","Volkswagen":"Golf SportWagen|Golf Alltrack"},
    "Coupe":{"Toyota":"GR86|86|GR Supra|Supra","Subaru":"BRZ","Nissan":"GT-R|Z","Lexus":"RC|LC","Porsche":"718 Cayman","BMW":"M2"},
    "Convertible":{"Porsche":"718 Boxster","Mazda":"MX-5 Miata","Honda":"S2000","Pontiac":"Solstice","Saturn":"Sky"},
    "Sedan":{"Toyota":"Camry|Avalon|Corolla|Corolla Hybrid|Crown","Honda":"Accord","Nissan":"Altima|Sentra|Versa|Maxima","Hyundai":"Elantra|Elantra N|Sonata","Kia":"K5|Forte","Genesis":"G70|G80|G90","Tesla":"Model 3|Model S","Lucid":"Air","Cadillac":"CT4|CT5|CT4-V|CT5-V","Volkswagen":"Jetta|Jetta GLI|Arteon","Lexus":"ES|IS|LS|HS","Acura":"TLX","BMW":"3 Series|5 Series|7 Series|M3|M5","Audi":"A3|A4|A6|A8|S3|S4|S6|S8","Lincoln":"MKZ|Continental|MKS","Chrysler":"300|Sebring","Mitsubishi":"Lancer|Mirage G4","Buick":"Regal|Verano|LaCrosse"}
}.items()}
ELECTRIC = _pairs({"Tesla":"Model 3|Model Y|Model S|Model X|Cybertruck","Rivian":"R1T|R1S","Lucid":"Air|Gravity","Ford":"Mustang Mach-E|F-150 Lightning","Chevrolet":"Bolt EV|Bolt EUV|Silverado EV","Hyundai":"Ioniq 5|Ioniq 6|Ioniq 9","Kia":"EV6|EV9","Nissan":"Leaf|Ariya","Porsche":"Taycan","Subaru":"Solterra","Honda":"Prologue","Acura":"ZDX","BMW":"i3|i4|i5|i7|iX","Volkswagen":"ID.4|ID. Buzz","Cadillac":"Lyriq|Optiq|Celestiq","Lexus":"RZ","Rolls-Royce":"Spectre","Fisker":"Ocean","Fiat":"500e"})
SPORT_TARGETS=(("Ford","Mustang"),("Chevrolet","Corvette"),("Dodge","Challenger"),("Porsche","911"),("BMW","M3"),("Toyota","GR86"),("Mazda","MX-5 Miata"),("Subaru","WRX"),("Nissan","Z"),("Honda","Civic Type R"),("Audi","R8"),("Chevrolet","Camaro"),("Ford","Ranger Raptor"),("Hyundai","Elantra N"),("Lexus","RC"),("Acura","NSX"))

def family(v):
    make,model,trim=normalize_model_trim(v.make,v.model,v.trim)
    return (norm(make),norm(model)),norm(trim)

def body_style(v):
    p,t=family(v)
    # Explicit listing body/trim wins over family hints, especially older coupes.
    explicit=norm(v.body_style)
    for text in (explicit,t):
        for rx,label in ((r"\b(convertible|cabriolet|roadster|spider|spyder)\b","Convertible"),(r"\b(coupe|fastback)\b","Coupe"),(r"\b(hatchback|liftback)\b","Hatchback"),(r"\b(wagon|avant|sportback wagon)\b","Wagon"),(r"\b(sedan|saloon)\b","Sedan"),(r"\b(suv|crossover)\b","SUV / Crossover"),(r"\b(pickup|truck|crew cab|regular cab|double cab)\b","Truck"),(r"\b(minivan)\b","Minivan"),(r"\b(cargo van|passenger van|van)\b","Van")):
            if re.search(rx,text): return label
    for kind,models in BODY.items():
        if p in models: return kind
    # Civic and Mazda3 have multiple body styles; don't guess from an empty trim.
    return ""

def category_matches(v, category):
    p,t=family(v); make,model=p
    if category=="Any": return True
    if category=="Sports / Performance":
        # "Sport" appearance trim alone is not a performance car.
        return p in SPORTS or (make in EXOTIC_SPORT and model not in {"urus","purosangue"}) or (
            make=="mercedes benz" and bool(re.search(r"\bamg\s+(?:[a-z]+\s+)?(?:35|43|45|53|55|63)\b",t))) or (
            make=="bmw" and bool(re.search(r"\bm(?:240|340|440|550|760)i?\b",t))) or (
            make=="cadillac" and bool(re.search(r"\bblackwing\b",t)))
    if category=="Luxury": return make in LUXURY
    if category=="Family": return body_style(v) in {"SUV / Crossover","Minivan","Wagon"}
    if category=="Off-road": return p in OFFROAD or (
        make in {"toyota","ford","chevrolet","gmc","ram","jeep","nissan"} and bool(re.search(r"\b(trd pro|zr2|tremor|trail boss|at4|rubicon|rebel|pro 4x|raptor)\b",t)))
    if category=="Economy": return p in ECONOMY
    return False

def fuel_type(v):
    p,t=family(v)
    explicit=norm(v.fuel_type)
    engine=norm(v.engine)
    combined=" ".join((explicit,engine,t))
    if re.search(r"\b(plug in hybrid|phev|4xe)\b",combined) or p in _pairs({"Toyota":"RAV4 Prime|Prius Prime","Jeep":"Wrangler 4xe"}): return "Plug-in hybrid"
    if p in ELECTRIC or explicit in {"electric","ev","bev","battery electric"}: return "Electric"
    fuel=configuration_fuel(v.model,v.trim,v.fuel_type or v.engine)
    if fuel=="phev": return "Plug-in hybrid"
    if fuel=="hybrid" or p in _pairs({"Toyota":"Prius|Corolla Hybrid|Corolla Cross Hybrid|Venza"}): return "Hybrid"
    if fuel=="ev": return "Electric"
    if re.search(r"\b(diesel|duramax|power stroke|cummins diesel|ecodiesel|tdi)\b",combined): return "Diesel"
    if re.search(r"\b(gasoline|gas|petrol|unleaded|flex fuel)\b",combined): return "Gasoline"
    return ""

def drivetrain(v):
    d=drive(v.drivetrain)
    if d: return d.upper()
    t=norm(v.trim)
    d=drive(t.split()[-1]) if t else ""
    if d: return d.upper()
    return ""

def transmission(v):
    text=norm(v.transmission or v.trim)
    if re.search(r"\b(cvt|ecvt|continuously variable)\b",text): return "CVT"
    if re.search(r"\b(manual|[5-7] speed manual)\b",text): return "Manual"
    if re.search(r"\b(automatic|dct|dual clutch|pdk|automatic transmission)\b",text): return "Automatic"
    return ""

def selection_reasons(v,f):
    p,_=family(v)
    reasons=[]
    if f.makes and p[0] not in {norm(canonical_make(m)) for m in f.makes}: reasons.append("Make not selected")
    if f.models and p[1] not in {norm(normalize_model_trim(v.make,m)[1]) for m in f.models}: reasons.append("Model not selected")
    for field,actual in (("body_style",body_style),("fuel_type",fuel_type),("drivetrain",drivetrain),("transmission",transmission)):
        wanted=getattr(f,field,"Any")
        if wanted!="Any" and actual(v)!=wanted: reasons.append(field.replace("_"," ").title()+" not matched")
    if not category_matches(v,f.vehicle_category): reasons.append("Vehicle category not matched")
    return reasons

def discovery_keyword(f):
    return " ".join(dict.fromkeys(x for x in [*f.makes,*f.models,f.query,
        "" if f.body_style=="Any" else f.body_style,
        "" if f.vehicle_category=="Any" else f.vehicle_category.replace(" / "," "),
        "" if f.fuel_type=="Any" else f.fuel_type,
        "" if f.drivetrain=="Any" else f.drivetrain,
        "" if f.transmission=="Any" else f.transmission] if x))


def reported_attributes(text):
    """Extract only explicitly labeled, unambiguous specifications from cards."""
    out={}
    specs={
        "fuel_type":r"\bFuel(?: type)?\s*:\s*(Plug[- ]in hybrid|Hybrid|Electric|Diesel|Gasoline|Gas|Petrol)\b",
        "body_style":r"\bBody(?: style| type)?\s*:\s*(SUV|Crossover|Sedan|Coupe|Convertible|Hatchback|Wagon|Pickup|Truck|Minivan|Van)\b",
        "transmission":r"\bTransmission\s*:\s*(CVT|Automatic|Manual|[5-9][- ]speed (?:Automatic|Manual))\b",
    }
    for field,pattern in specs.items():
        vals={m.group(1).strip() for m in re.finditer(pattern,text or "",re.I)}
        if len({x.casefold() for x in vals})==1: out[field]=next(iter(vals))
    return out

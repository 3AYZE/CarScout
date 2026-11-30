from __future__ import annotations

import re
from typing import Iterable

# Canonical US-market model families used to keep multi-word model names out of the
# trim field. This is deliberately local/offline; it is not a paid VIN/model API.
MODEL_FAMILIES: dict[str, tuple[str, ...]] = {
    "Toyota": (
        "Avalon", "86", "MR2", "Celica", "Solara", "FJ Cruiser", "Yaris iA", "Corolla iM", "C-HR", "Yaris", "Corolla Hatchback", "Corolla Cross Hybrid", "Corolla Hybrid", "Corolla Cross", "GR Corolla", "Grand Highlander",
        "Land Cruiser", "RAV4 Prime", "Prius Prime", "Crown Signia", "Corolla", "Matrix",
        "Camry", "Prius", "RAV4", "Highlander", "4Runner", "Tacoma", "Tundra",
        "Sienna", "Crown", "bZ4X", "GR86", "Supra", "Sequoia", "Venza", "Mirai",
    ),
    "Lexus": ("RX", "RZ", "NX", "UX", "ES", "IS", "LS", "GX", "LX", "LC", "RC", "HS", "CT", "SC"),
    "Honda": ("Civic Type R", "Civic Si", "Prelude", "S2000", "Fit", "Element", "CR-Z", "Clarity", "Insight", "CR-V", "HR-V", "Civic Hatchback", "Civic", "Accord", "Pilot", "Passport", "Ridgeline", "Prologue", "Odyssey"),
    "Acura": ("NSX", "RSX", "Integra", "TLX", "RDX", "MDX", "ZDX", "TSX", "RLX", "TL"),
    "BMW": ("1 Series", "2 Series", "3 Series", "4 Series", "5 Series", "7 Series", "8 Series", "Z3", "M6", "M2", "M3", "M4", "M5", "M8", "X1", "X2", "X3", "X4", "X5", "X6", "X7", "XM", "Z4", "i3", "i4", "i5", "i7", "i8", "iX"),
    "Mercedes-Benz": ("A-Class", "C-Class", "E-Class", "S-Class", "G-Class", "ML-Class", "R-Class", "CLA", "CLS", "GLA", "GLB", "GLC", "GLE", "GLK", "GLS", "EQB", "EQE", "EQS", "AMG GT", "SLC", "SL"),
    "Audi": ("RS e-tron GT", "e-tron GT", "RS 6 Avant", "Q4 e-tron", "A4 allroad", "A6 allroad", "RS 3", "RS 5", "RS 7", "RS Q8", "R8", "TT RS", "TT", "S3", "S4", "S5", "S6", "S7", "S8", "SQ5", "SQ7", "SQ8", "A3", "A4", "A5", "A6", "A7", "A8", "Q3", "Q5", "Q7", "Q8", "e-tron"),
    "Volkswagen": ("Atlas Cross Sport", "Golf SportWagen", "Golf Alltrack", "Golf GTI", "Golf R", "ID. Buzz", "ID.4", "Jetta GLI", "Jetta", "Golf", "Passat", "Beetle", "Taos", "Tiguan", "Atlas", "Arteon", "CC"),
    "Ford": ("Focus RS", "Focus ST", "Fiesta ST", "Focus", "Fiesta", "Fusion", "Taurus", "Ranger Raptor", "Bronco Raptor", "F-150 Raptor", "Mustang Mach-E", "Bronco Sport", "F-150 Lightning", "Transit Connect", "F-150", "Super Duty", "Escape", "Edge", "Explorer", "Expedition", "EcoSport", "Bronco", "Mustang", "Maverick", "Ranger", "Transit", "C-Max", "Flex"),
    "Chevrolet": ("Silverado 1500", "Silverado 2500HD", "Silverado 3500HD", "Silverado EV", "Monte Carlo", "Bolt EUV", "Bolt EV", "Trailblazer", "SS", "Impala", "Cruze", "Sonic", "Aveo", "Cobalt", "Equinox", "Traverse", "Suburban", "Colorado", "Corvette", "Camaro", "Malibu", "Trax", "Blazer", "Tahoe", "Spark", "HHR", "Express"),
    "Cadillac": ("ATS", "CTS", "XTS", "CT4-V", "CT5-V", "CTS-V", "CT4", "CT5", "XT4", "XT5", "XT6", "SRX", "Escalade", "Lyriq", "Optiq", "Celestiq"),
    "Buick": ("Encore GX", "Encore", "Envista", "Envision", "Enclave", "LaCrosse", "Regal", "Verano"),
    "GMC": ("Sierra 1500", "Sierra 2500HD", "Sierra 3500HD", "Hummer EV", "Yukon XL", "Terrain", "Acadia", "Yukon", "Canyon", "Savana"),
    "Kia": ("K4 Hatchback", "K5", "K4", "Forte", "Rio", "Stinger", "Cadenza", "K900", "Soul", "Seltos", "Sportage", "Sorento", "Telluride", "Carnival", "Sedona", "Niro", "EV6", "EV9"),
    "Hyundai": ("Elantra N", "Veloster N", "Genesis Coupe", "Ioniq 5", "Ioniq 6", "Ioniq 9", "Veloster", "Accent", "Santa Fe", "Santa Cruz", "Ioniq", "Elantra", "Sonata", "Venue", "Kona", "Tucson", "Palisade", "Nexo"),
    "Genesis": ("G70", "G80", "G90", "GV60", "GV70", "GV80"),
    "Mazda": ("Mazdaspeed3", "MX-5 Miata", "MX-30 EV", "RX-7", "RX-8", "Mazda3", "CX-30", "CX-50", "CX-70", "CX-90", "CX-5", "CX-7", "CX-9", "Protege", "Tribute"),
    "Subaru": ("WRX STI", "Impreza", "Legacy", "Crosstrek", "Forester", "Outback", "Ascent", "Tribeca", "WRX", "BRZ", "Baja", "Solterra"),
    "Nissan": ("Rogue Sport", "GT-R", "370Z", "350Z", "Altima", "Sentra", "Versa", "Maxima", "Kicks", "Rogue", "Murano", "Pathfinder", "Armada", "Frontier", "Titan", "Xterra", "Quest", "Juke", "Cube", "NV200", "Ariya", "Leaf", "Z"),
    "INFINITI": ("Q50", "Q60", "QX50", "QX55", "QX60", "QX80", "G35", "G37", "EX35", "JX35"),
    "Volvo": ("C40 Recharge", "S60", "S90", "V60", "V70", "V90", "XC40", "XC60", "XC70", "XC90", "EX30", "EX40", "EC40", "EX90", "S40", "S80", "V50"),
    "Jeep": ("Grand Cherokee L", "Grand Cherokee", "Grand Wagoneer", "Wrangler 4xe", "Compass", "Renegade", "Cherokee", "Commander", "Liberty", "Patriot", "Wrangler", "Gladiator", "Wagoneer"),
    "Ram": ("1500 Classic", "ProMaster", "1500", "2500", "3500", "Dakota"),
    "Dodge": ("Grand Caravan", "Viper", "Dart", "Journey", "Caliber", "Avenger", "Magnum", "Charger", "Challenger", "Durango", "Hornet", "Neon"),
    "Chrysler": ("Town & Country", "PT Cruiser", "Pacifica", "Voyager", "Sebring", "Crossfire", "300"),
    "Land Rover": ("Range Rover Sport", "Range Rover Velar", "Range Rover Evoque", "Range Rover", "Discovery Sport", "Discovery", "Defender", "Freelander", "LR4", "LR2"),
    "Jaguar": ("F-PACE", "E-PACE", "I-PACE", "F-TYPE", "X-Type", "S-Type", "XE", "XF", "XJ"),
    "Lincoln": ("Continental", "Town Car", "Corsair", "Nautilus", "Aviator", "Navigator", "MKZ", "MKS", "MKT"),
    "Mitsubishi": ("Outlander Sport", "Eclipse Cross", "Mirage G4", "Outlander", "Lancer", "Montero", "Raider", "Galant", "Mirage"),
    "Fiat": ("124 Spider", "500X", "500L", "500e", "500"),
    "Smart": ("Fortwo",),
    "MINI": ("Cooper Countryman", "Cooper Hardtop", "Countryman", "Clubman", "Hardtop", "Convertible", "Cooper"),
    "Porsche": ("718 Cayman", "718 Boxster", "911", "Macan", "Cayenne", "Panamera", "Taycan"),
    "Alfa Romeo": ("Giulia", "Stelvio", "Tonale"),
    "Tesla": ("Model 3", "Model Y", "Model S", "Model X", "Cybertruck"),
    "Rivian": ("R1T", "R1S"),
    "Polestar": ("Polestar 2", "Polestar 3", "Polestar 4", "2", "3", "4"),
    "Lucid": ("Air", "Gravity"),
    "Ferrari": ("296 GTB", "296 GTS", "SF90 Stradale", "SF90 Spider", "F8 Tributo", "F8 Spider", "488 GTB", "488 Spider", "458 Italia", "458 Spider", "Roma Spider", "Roma", "Portofino", "Purosangue", "812 Superfast", "12Cilindri", "California"),
    "Lamborghini": ("Huracan", "Aventador", "Revuelto", "Temerario", "Urus", "Gallardo", "Murcielago"),
    "McLaren": ("Artura", "720S", "750S", "570S", "600LT", "765LT", "GT", "GTS", "P1", "MP4-12C"),
    "Aston Martin": ("DB11", "DB12", "DB9", "DBS", "Vantage", "Vanquish", "DBX", "Rapide"),
    "Bentley": ("Continental GT", "Flying Spur", "Bentayga", "Mulsanne"),
    "Rolls-Royce": ("Spectre", "Cullinan", "Ghost", "Phantom", "Wraith", "Dawn"),
    "Maserati": ("GranTurismo", "GranCabrio", "Ghibli", "Quattroporte", "Grecale", "Levante", "MC20"),
    "Lotus": ("Emira", "Evora", "Elise", "Exige", "Eletre", "Emeya"),
    "Bugatti": ("Chiron", "Veyron", "Tourbillon"),
    "Fisker": ("Ocean", "Karma"),
    "Scion": ("FR-S", "tC", "xB", "xD", "iA", "iM", "iQ"),
    "Pontiac": ("GTO", "G8", "Solstice", "Firebird", "Grand Prix", "Vibe"),
    "Saturn": ("Sky", "Aura", "Vue", "Ion", "Outlook", "Astra"),
    "Mercury": ("Grand Marquis", "Milan", "Mariner", "Mountaineer", "Cougar"),
    "Saab": ("9-3", "9-5", "9-7X"),
    "Suzuki": ("Kizashi", "SX4", "Grand Vitara", "Equator"),
    "Hummer": ("H1", "H2", "H3"),
    "Isuzu": ("Ascender", "Rodeo", "Trooper"),
    "Oldsmobile": ("Alero", "Aurora", "Bravada", "Cutlass"),
    "Plymouth": ("Prowler", "Barracuda", "Road Runner"),
    "Karma": ("Revero", "GS-6"),
}

MAKE_CANONICAL = {
    "mercedes benz": "Mercedes-Benz",
    "mercedes-benz": "Mercedes-Benz",
    "mercedesbenz": "Mercedes-Benz",
    "mercedes": "Mercedes-Benz",
    "land rover": "Land Rover",
    "landrover": "Land Rover",
    "alfa romeo": "Alfa Romeo",
    "alfaromeo": "Alfa Romeo",
    "aston martin": "Aston Martin",
    "astonmartin": "Aston Martin",
    "mini": "MINI",
    "infiniti": "INFINITI",
    "gmc": "GMC",
    "bmw": "BMW",
    "vw": "Volkswagen",
    "chevy": "Chevrolet",
    "rolls royce": "Rolls-Royce",
    "mclaren": "McLaren",
}

# Known discontinued US-market models. This list is intentionally conservative; an
# unlisted model is simply treated as "current status unknown" rather than guessed.
# An entry only suppresses a *current new-car* comparison; historical MSRP stays usable.
# Keys are stored normalized (casefolded, punctuation removed) so hyphenated names
# match the same "_norm" form the lookup uses.
DISCONTINUED_MODEL_END_YEAR: dict[tuple[str, str], int] = {
    ("chevrolet", "spark"): 2022,
    ("chevrolet", "malibu"): 2025,
    ("chevrolet", "camaro"): 2024,
    ("chevrolet", "impala"): 2020,
    ("chevrolet", "cruze"): 2019,
    ("chevrolet", "sonic"): 2020,
    ("chrysler", "300"): 2023,
    ("chrysler", "sebring"): 2010,
    ("dodge", "challenger"): 2023,
    ("dodge", "journey"): 2020,
    ("dodge", "dart"): 2016,
    ("ford", "fiesta"): 2019,
    ("ford", "fusion"): 2020,
    ("ford", "taurus"): 2019,
    ("ford", "c max"): 2018,
    ("ford", "flex"): 2019,
    ("ford", "ecosport"): 2022,
    ("ford", "edge"): 2024,
    ("honda", "fit"): 2020,
    ("honda", "clarity"): 2021,
    ("hyundai", "ioniq"): 2022,
    ("hyundai", "accent"): 2022,
    ("infiniti", "q60"): 2022,
    ("jeep", "cherokee"): 2023,
    ("jeep", "liberty"): 2012,
    ("jeep", "patriot"): 2017,
    ("kia", "stinger"): 2023,
    ("kia", "cadenza"): 2020,
    ("kia", "rio"): 2023,
    ("kia", "forte"): 2024,
    ("lincoln", "mkz"): 2020,
    ("lincoln", "continental"): 2020,
    ("lincoln", "mks"): 2016,
    ("lincoln", "mkt"): 2019,
    ("lincoln", "town car"): 2011,
    ("lexus", "gs"): 2020,
    ("mazda", "cx 9"): 2023,
    ("mazda", "cx 7"): 2012,
    ("mitsubishi", "lancer"): 2017,
    ("nissan", "maxima"): 2023,
    ("nissan", "juke"): 2017,
    ("nissan", "xterra"): 2015,
    ("subaru", "legacy"): 2025,
    ("toyota", "avalon"): 2022,
    ("toyota", "yaris"): 2020,
    ("toyota", "c hr"): 2022,
    ("volkswagen", "arteon"): 2024,
    ("volkswagen", "golf"): 2021,
    ("volkswagen", "passat"): 2022,
    ("volkswagen", "beetle"): 2019,
    ("bmw", "i3"): 2021,
    ("bmw", "i8"): 2020,
    ("buick", "regal"): 2020,
    ("buick", "verano"): 2017,
    ("cadillac", "ct6"): 2020,
    ("acura", "rlx"): 2020,
    ("volvo", "s80"): 2016,
}


def _norm(value: str) -> str:
    value = (value or "").lower().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def canonical_make(make: str) -> str:
    n = _norm(make)
    if n in MAKE_CANONICAL:
        return MAKE_CANONICAL[n]
    # Preserve common manufacturer capitalization where possible.
    for known in MODEL_FAMILIES:
        if _norm(known) == n:
            return known
    return (make or "Unknown").strip() or "Unknown"


def known_models(make: str) -> tuple[str, ...]:
    cm = canonical_make(make)
    models = MODEL_FAMILIES.get(cm, ())
    return tuple(sorted(models, key=lambda x: len(_norm(x).split()), reverse=True))


def _prefix_end(text: str, nm: str) -> int:
    """Original-text offset just after the normalized prefix ``nm``.

    Counting words is not safe: normalized names may split hyphenated models
    (``CR-V``, ``ID.4``) or expand an ampersand (``Town & Country`` becomes
    ``town and country``). Consuming original tokens until the normalized
    prefix matches handles all of those without guessing.
    """
    spans = list(re.finditer(r"[A-Za-z0-9]+", text))
    if not spans:
        return 0
    for index in range(1, len(spans) + 1):
        if _norm(text[:spans[index - 1].end()]) == nm:
            return spans[index - 1].end()
    return spans[min(len(nm.split()), len(spans)) - 1].end()


def _prefix_model(make: str, text: str) -> tuple[str | None, str]:
    ntext = _norm(text)
    for model in known_models(make):
        nm = _norm(model)
        if ntext == nm:
            return model, ""
        if ntext.startswith(nm + " "):
            end = _prefix_end(text, nm)
            return model, text[end:].strip(" -/")
    return None, text.strip()


def normalize_model_trim(make: str, model: str, trim: str = "") -> tuple[str, str, str]:
    """Return canonical make/model/trim and repair common parser splits.

    Example: Toyota + model="Corolla" + trim="Hatchback SE" becomes
    Toyota + model="Corolla Hatchback" + trim="SE".
    """
    cmake = canonical_make(make)
    if _norm(trim) == _norm(model):
        trim = ""
    combined = " ".join(x for x in [model, trim] if (x or "").strip()).strip()
    # GR Supra and Supra are the same US-market family, unlike GR Corolla.
    if cmake=="Toyota":
        combined=re.sub(r"^GR\s+Supra\b","Supra",combined,flags=re.I)
    if cmake=="Honda":
        combined=re.sub(r"^Civic\s+Sedan\b", "Civic", combined, flags=re.I)
    matched, remainder = _prefix_model(cmake, combined)
    if matched:
        return cmake, matched, remainder

    # If the model itself is already a known canonical spelling, preserve it and only
    # normalize the make. Otherwise do not guess a multi-word model.
    nmodel = _norm(model)
    for candidate in known_models(cmake):
        if _norm(candidate) == nmodel:
            return cmake, candidate, (trim or "").strip()
    return cmake, (model or "Unknown").strip() or "Unknown", (trim or "").strip()


def split_vehicle_title(title: str) -> tuple[int | None, str, str, str]:
    text = re.sub(r"\s+", " ", title or "").strip()
    text = re.sub(r"^(Used|Certified|CPO|Pre-Owned|New|HondaTrue Certified)\s+", "", text, flags=re.I)
    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", text)
    year = int(year_match.group(1)) if year_match else None
    rest = text[year_match.end():].strip() if year_match else text
    if not rest:
        return year, "Unknown", "Unknown", ""

    # Longest make first.
    make_candidates = sorted(set(MODEL_FAMILIES) | {"Mercedes-Benz", "Land Rover", "Alfa Romeo", "Aston Martin"}, key=len, reverse=True)
    make = None
    remainder = rest
    for candidate in make_candidates:
        cn = _norm(candidate)
        rn = _norm(rest)
        if rn == cn or rn.startswith(cn + " "):
            make = candidate
            remainder = rest[_prefix_end(rest, cn):].strip(" -/")
            break
    if make is None:
        words = rest.split()
        make = words[0] if words else "Unknown"
        remainder = " ".join(words[1:])
    make = canonical_make(make)

    # Match alternate marketing spelling before normalizing the family.
    if make=="Toyota":
        remainder=re.sub(r"^GR\s+Supra\b","Supra",remainder,flags=re.I)
    model, trim = _prefix_model(make, remainder)
    if model:
        make,model,trim=normalize_model_trim(make,model,trim)
        return year, make, model, trim

    words = remainder.split()
    if not words:
        return year, make, "Unknown", ""
    return year, make, words[0], " ".join(words[1:])


def is_known_discontinued(make: str, model: str, current_year: int) -> tuple[bool, int | None]:
    key = (_norm(make), _norm(model))
    end = DISCONTINUED_MODEL_END_YEAR.get(key)
    return (bool(end and end < current_year), end)


def reference_variant_compatible(make, model, trim, reference_label):
    cm, family, _ = normalize_model_trim(make, model, trim)
    label = _norm(reference_label)
    special = {"Ford": ("Ranger Raptor", "Bronco Raptor", "F-150 Raptor"),
               "Honda": ("Civic Type R", "Civic Si"),
               "BMW": ("M2", "M3", "M4", "M5", "M8")}.get(cm, ())
    for variant in special:
        if re.search(r"\b" + re.escape(_norm(variant)) + r"\b", label) and _norm(family) != _norm(variant):
            return False
    if cm == "Ford" and re.search(r"\braptor\b", label) and not _norm(family).endswith("raptor"):
        return False
    return True

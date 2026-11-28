from __future__ import annotations

import re
from typing import Iterable

# Canonical US-market model families used to keep multi-word model names out of the
# trim field. This is deliberately local/offline; it is not a paid VIN/model API.
MODEL_FAMILIES: dict[str, tuple[str, ...]] = {
    "Toyota": (
        "Corolla Hatchback", "Corolla Cross Hybrid", "Corolla Hybrid", "Corolla Cross", "GR Corolla", "Grand Highlander",
        "Land Cruiser", "RAV4 Prime", "Prius Prime", "Crown Signia", "Corolla",
        "Camry", "Prius", "RAV4", "Highlander", "4Runner", "Tacoma", "Tundra",
        "Sienna", "Crown", "bZ4X", "GR86", "Supra", "Sequoia", "Venza", "Mirai",
    ),
    "Lexus": ("RX", "RZ", "NX", "UX", "ES", "IS", "LS", "GX", "LX", "LC", "RC"),
    "Honda": ("Civic Type R", "Civic Si", "CR-V", "HR-V", "Civic Hatchback", "Civic", "Accord", "Pilot", "Passport", "Ridgeline", "Prologue", "Odyssey"),
    "Acura": ("Integra", "TLX", "RDX", "MDX", "ZDX"),
    "BMW": ("M2", "M3", "M4", "M5", "M8", "2 Series", "3 Series", "4 Series", "5 Series", "7 Series", "8 Series", "X1", "X2", "X3", "X4", "X5", "X6", "X7", "XM", "Z4", "i4", "i5", "i7", "iX"),
    "Mercedes-Benz": ("A-Class", "C-Class", "E-Class", "S-Class", "CLA", "CLS", "GLA", "GLB", "GLC", "GLE", "GLS", "EQB", "EQE", "EQS", "AMG GT"),
    "Audi": ("Q4 e-tron", "e-tron GT", "A3", "A4", "A5", "A6", "A7", "A8", "Q3", "Q5", "Q7", "Q8", "e-tron"),
    "Volkswagen": ("Atlas Cross Sport", "Golf GTI", "Golf R", "ID. Buzz", "ID.4", "Jetta GLI", "Jetta", "Golf", "Taos", "Tiguan", "Atlas", "Arteon"),
    "Ford": ("Ranger Raptor", "Bronco Raptor", "F-150 Raptor", "Mustang Mach-E", "Bronco Sport", "F-150 Lightning", "F-150", "Super Duty", "Escape", "Edge", "Explorer", "Expedition", "Bronco", "Mustang", "Maverick", "Ranger"),
    "Chevrolet": ("Silverado 1500", "Silverado 2500HD", "Silverado 3500HD", "Silverado EV", "Bolt EUV", "Bolt EV", "Trailblazer", "Equinox", "Traverse", "Suburban", "Colorado", "Corvette", "Camaro", "Malibu", "Trax", "Blazer", "Tahoe", "Spark"),
    "Cadillac": ("CT4", "CT5", "XT4", "XT5", "XT6", "Escalade", "Lyriq", "Optiq", "Celestiq"),
    "Buick": ("Encore GX", "Envista", "Envision", "Enclave"),
    "GMC": ("Sierra 1500", "Hummer EV", "Terrain", "Acadia", "Yukon", "Canyon"),
    "Kia": ("K5", "K4 Hatchback", "K4", "Forte", "Soul", "Seltos", "Sportage", "Sorento", "Telluride", "Carnival", "Niro", "EV6", "EV9"),
    "Hyundai": ("Santa Fe", "Santa Cruz", "Ioniq 5", "Ioniq 6", "Ioniq 9", "Elantra", "Sonata", "Venue", "Kona", "Tucson", "Palisade"),
    "Genesis": ("G70", "G80", "G90", "GV60", "GV70", "GV80"),
    "Mazda": ("MX-5 Miata", "MX-30 EV", "Mazda3", "CX-30", "CX-5", "CX-50", "CX-70", "CX-90"),
    "Subaru": ("Impreza", "Legacy", "Crosstrek", "Forester", "Outback", "Ascent", "WRX", "BRZ", "Solterra"),
    "Nissan": ("Altima", "Sentra", "Versa", "Maxima", "Kicks", "Rogue", "Murano", "Pathfinder", "Armada", "Frontier", "Titan", "Ariya", "Leaf", "Z"),
    "INFINITI": ("Q50", "Q60", "QX50", "QX55", "QX60", "QX80"),
    "Volvo": ("C40 Recharge", "S60", "S90", "V60", "V90", "XC40", "XC60", "XC90", "EX30", "EX40", "EC40", "EX90"),
    "Jeep": ("Grand Cherokee L", "Grand Cherokee", "Grand Wagoneer", "Wrangler 4xe", "Compass", "Renegade", "Cherokee", "Wrangler", "Gladiator", "Wagoneer"),
    "Ram": ("1500 Classic", "ProMaster", "1500", "2500", "3500"),
    "Dodge": ("Charger", "Challenger", "Durango", "Hornet"),
    "Chrysler": ("Pacifica", "Voyager", "300"),
    "Land Rover": ("Range Rover Sport", "Range Rover Velar", "Range Rover Evoque", "Range Rover", "Discovery Sport", "Discovery", "Defender"),
    "Jaguar": ("F-PACE", "E-PACE", "I-PACE", "F-TYPE", "XE", "XF", "XJ"),
    "Lincoln": ("MKZ", "Corsair", "Nautilus", "Aviator", "Navigator"),
    "Mitsubishi": ("Outlander Sport", "Eclipse Cross", "Outlander", "Mirage"),
    "MINI": ("Cooper Countryman", "Cooper Hardtop", "Countryman", "Clubman", "Hardtop", "Cooper"),
    "Porsche": ("718 Cayman", "718 Boxster", "911", "Macan", "Cayenne", "Panamera", "Taycan"),
    "Alfa Romeo": ("Giulia", "Stelvio", "Tonale"),
    "Tesla": ("Model 3", "Model Y", "Model S", "Model X", "Cybertruck"),
    "Rivian": ("R1T", "R1S"),
    "Polestar": ("Polestar 2", "Polestar 3", "Polestar 4", "2", "3", "4"),
    "Lucid": ("Air", "Gravity"),
}

MAKE_CANONICAL = {
    "mercedes benz": "Mercedes-Benz",
    "mercedes-benz": "Mercedes-Benz",
    "land rover": "Land Rover",
    "alfa romeo": "Alfa Romeo",
    "aston martin": "Aston Martin",
    "mini": "MINI",
    "infiniti": "INFINITI",
    "gmc": "GMC",
    "bmw": "BMW",
}

# Known discontinued US-market models. This list is intentionally conservative; an
# unlisted model is simply treated as "current status unknown" rather than guessed.
DISCONTINUED_MODEL_END_YEAR: dict[tuple[str, str], int] = {
    ("chevrolet", "spark"): 2022,
    ("chevrolet", "malibu"): 2025,
    ("chevrolet", "camaro"): 2024,
    ("chrysler", "300"): 2023,
    ("dodge", "challenger"): 2023,
    ("lincoln", "mkz"): 2020,
    ("lexus", "gs"): 2020,
    ("toyota", "avalon"): 2022,
    ("volkswagen", "arteon"): 2024,
    ("kia", "forte"): 2024,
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


def _prefix_model(make: str, text: str) -> tuple[str | None, str]:
    ntext = _norm(text)
    for model in known_models(make):
        nm = _norm(model)
        if ntext == nm:
            return model, ""
        if ntext.startswith(nm + " "):
            # Consume the same number of original words. Normalization only changes
            # punctuation, so token count is stable enough for listing titles.
            # Normalized tokens may split hyphenated models (CR-V, ID.4) into
            # several pieces. Slice using original token offsets, not word count.
            spans = list(re.finditer(r"[A-Za-z0-9]+", text))
            end = spans[len(nm.split())-1].end()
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
            spans = list(re.finditer(r"[A-Za-z0-9]+", rest))
            remainder = rest[spans[len(cn.split())-1].end():].strip(" -/")
            break
    if make is None:
        words = rest.split()
        make = words[0] if words else "Unknown"
        remainder = " ".join(words[1:])
    make = canonical_make(make)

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

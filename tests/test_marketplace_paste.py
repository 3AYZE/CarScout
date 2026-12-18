import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_internal"))
from app.marketplace_paste import extract, MAX_TEXT


def _full_page(title, money, date_line, mileage_line, marker, description, stop, city_state):
    return (
        f"{title}\n{money}\n{date_line}\n{mileage_line}\n{marker}\n{description}\n"
        f"{stop}\n{city_state}\nSeller Name\n(1)\n"
    )


@pytest.mark.parametrize("language,text,expected", [
    ("english", """2018 Honda Civic LX
Listed price: $12,500
Odometer: 65,000 mi
Listed in Phoenix, AZ
About this vehicle
Mileage: 65,000
Seller's description
Clean title. Runs great.
See more
Phoenix, AZ · seller location only
Seller information
John
(5)""", {"title": "2018 Honda Civic LX", "price": "12500", "miles": "65000", "city": "Phoenix", "state": "AZ", "description": "Clean title. Runs great."}),
    ("chinese", """2009 Audi a4 2.0T Premium Sedan 4D
US$ 1,000
4周前 · North Las Vegas, NV
关于此车辆
行驶里程：124,000英里
卖家描述
MECHANIC SPECIAL. Runs and drives.
 查看更多
North Las Vegas, NV · 我们只提供大概位置
卖家信息
Seller Name
(12)""", {"title": "2009 Audi a4 2.0T Premium Sedan 4D", "price": "1000", "miles": "124000", "city": "North Las Vegas", "state": "NV", "description": "MECHANIC SPECIAL. Runs and drives."}),
    ("spanish", """2020 Toyota Camry
US$ 18,000
Hace 4 semanas · Las Vegas, NV
Kilometraje: 50,000 millas
Descripción del vendedor
Precio real $18k.
Ver más
Las Vegas, NV · ubicación aproximada
Información del vendedor
Juan
(3)""", {"title": "2020 Toyota Camry", "price": "18000", "miles": "50000", "city": "Las Vegas", "state": "NV", "description": "Precio real $18k."}),
    ("french", """2021 Honda Accord Sport
$24,000
Il y a 2 semaines · Dallas, TX
Kilométrage : 32,000 miles
Description du vendeur
Entretien à jour.
Voir plus
Dallas, TX · emplacement approximatif
Informations sur le vendeur
Pierre
(2)""", {"title": "2021 Honda Accord Sport", "price": "24000", "miles": "32000", "city": "Dallas", "state": "TX", "description": "Entretien à jour."}),
    ("german", """2019 Ford F-150 XLT
$31,500
Vor 3 Wochen · Houston, TX
Kilometerstand: 70,000 miles
Beschreibung des Verkäufers
Sehr guter Zustand.
Mehr anzeigen
Houston, TX · ungefährer Standort
Verkäuferinformationen
Hans
(4)""", {"title": "2019 Ford F-150 XLT", "price": "31500", "miles": "70000", "city": "Houston", "state": "TX", "description": "Sehr guter Zustand."}),
    ("portuguese", """2020 Chevrolet Malibu LT
$15,900
Há 1 semana · Miami, FL
Quilometragem: 41,000 miles
Descrição do vendedor
Único dono.
Ver mais
Miami, FL · localização aproximada
Informações do vendedor
Carlos
(1)""", {"title": "2020 Chevrolet Malibu LT", "price": "15900", "miles": "41000", "city": "Miami", "state": "FL", "description": "Único dono."}),
])
def test_paste_localized_facebook_page(language, text, expected):
    result = extract(text)
    for key, value in expected.items():
        assert result[key] == value


def test_paste_stops_at_localized_see_more_and_seller_info():
    text = """2020 Toyota Camry
$18,000
Las Vegas, NV
Seller's description
Line one.
See more
Line two should not appear.
Seller information
Name
"""
    result = extract(text)
    assert result["description"] == "Line one."


def test_paste_conflicting_fields_are_ignored():
    text = """2020 Toyota Camry
$500
$18,000
Mileage: 50000
Mileage: 60000
Las Vegas, NV
Seller's description
Actual price $18k
"""
    result = extract(text)
    assert "price" not in result
    assert "miles" not in result


def test_paste_empty_text_raises():
    with pytest.raises(ValueError, match="empty"):
        extract("   \n  ")


def test_paste_too_large_raises():
    with pytest.raises(ValueError, match="Paste one listing"):
        extract("2020 Toyota Camry\n" + ("x" * (MAX_TEXT + 1)))


def test_paste_no_recognizable_fields_raises():
    with pytest.raises(ValueError, match="No recognizable"):
        extract("hello world\nfoo bar")
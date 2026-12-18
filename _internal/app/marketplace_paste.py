"""Parse user-selected text locally; no browser, clipboard polling, or network."""
import re
from .marketplace_links import route
from .marketplace_validation import US_STATES

MAX_TEXT=60000
AMOUNT=r'\$?\s*\d[\d,]{0,12}(?:\.\d{1,3})?\s*[kK]?'
MONEY=r'(?:(?:US|CA|AU|NZ|HK)\$|USD\s*|\$)\s*\d[\d,]{0,12}(?:\.\d{1,3})?\s*[kK]?'
MARKER=r"^\s*(?:seller.s description|卖家描述|descripci[oó]n(?:\s+del\s+vendedor)?|description du vendeur|description|beschreibung(?:\s+des\s+verkäufers)?|descrição(?:\s+do\s+vendedor)?|描述)\s*(?:[:：]|$)"
STOP=r"^\s*(?:卖家信息|seller information|more from this seller|发消息给卖家|查看更多|see more|información del vendedor|informations sur le vendeur|verkäuferinformationen|informações do vendedor|más de este vendedor|plus de ce vendeur|mehr von diesem verkäufer|mais deste vendedor|enviar mensaje(?:\s+al\s+vendedor)?|envoyer un message(?:\s+au\s+vendeur)?|nachricht senden|enviar mensagem(?:\s+ao\s+vendedor)?|ver más|voir plus|mehr anzeigen|ver mais)\s*$"
LOCATION_END=r"^\s*[A-Za-z][A-Za-z .'\-]{0,70},\s*[A-Za-z]{2}\s*[·•|]"


def extract(text):
    """Extract explicit listing header fields; preserve seller description verbatim."""
    if len(text)>MAX_TEXT: raise ValueError("Paste one listing, not an entire search results page.")
    if not text.strip(): raise ValueError("Clipboard is empty.")
    from .marketplace_import import identify, parse_input
    from .vehicle_identity import known_models
    result={}
    lines=text.replace("\r\n","\n").replace("\r","\n").splitlines()
    urls=set()
    for match in re.finditer(r'https://[^\s<>"\x27]+',text):
        routed=route(match.group().rstrip(").,;"))
        if routed and routed[0]=="item": urls.add(routed[1])
    if len(urls)>1: raise ValueError("Multiple listing URLs found. Copy one vehicle at a time.")
    if urls: result["url"]=next(iter(urls))
    marker=next((i for i,line in enumerate(lines) if re.match(MARKER,line,re.I)),None)
    header=lines if marker is None else lines[:marker]
    if marker is not None:
        first=re.sub(r"^\s*(?:seller.s description|卖家描述|descripci[oó]n(?:\s+del\s+vendedor)?|description du vendeur|description|beschreibung(?:\s+des\s+verkäufers)?|descrição(?:\s+do\s+vendedor)?|描述)\s*[:：]?\s*","",lines[marker],flags=re.I).lstrip("\ufffc \t")
        body=[first] if first.strip() else []
        for line in lines[marker+1:]:
            if re.match(STOP,line,re.I) or re.match(LOCATION_END,line): break
            body.append(line)
        result["description"]="\n".join(body).strip()
    titles=set(); prices=set(); miles=set(); locations=set()
    for raw in header:
        line=raw.strip()
        title=re.sub(r"^vehicle title\s*:\s*|^title\s*:\s*","",line,flags=re.I)
        if re.match(r"^(?:19|20)\d{2}\s+",title) and len(title)<=500:
            y,m,n,t=identify(title)
            if y and n in known_models(m): titles.add(title)
        price=re.fullmatch(r"(?:advertised price|listed price|price)\s*[:：]\s*("+AMOUNT+r"|free)|("+MONEY+r"|free)",line,re.I)
        if price:
            raw_price=next(g for g in price.groups() if g is not None)
            raw_price=re.sub(r"^(?:(?:US|CA|AU|NZ|HK)\$|USD\s*|\$)\s*","",raw_price,flags=re.I)
            prices.add(parse_input(raw_price))
        mileage=re.fullmatch(r"(?:mileage|odometer|vehicle miles|driven|kilometraje|kilométrage|kilometerstand|quilometragem|行驶里程|里程)\s*[:：]?\s*("+AMOUNT+r")\s*(?:miles|mi|kilometers|km|millas|英里)?",line,re.I)
        if mileage: miles.add(parse_input(mileage.group(1)))
        loc=re.search(r"(?:^|[·•|]\s*)(?:listed\b[^,\n]{0,48}?\bin\s+|(?:location|ubicación|lieu|standort|localização|位置)\s*[:：]\s*)?([A-Za-z][A-Za-z .'\-]{0,70}),\s*([A-Za-z]{2})\s*(?:$|[·•|])",line,re.I)
        if loc and loc.group(2).upper() in US_STATES: locations.add((loc.group(1).strip(),loc.group(2).upper()))
    if len(titles)>1: raise ValueError("Multiple vehicle titles found. Copy one listing at a time.")
    if titles: result["title"]=next(iter(titles))
    if len(prices)==1: result["price"]=str(next(iter(prices)))
    if len(miles)==1: result["miles"]=str(next(iter(miles)))
    if len(locations)==1: result["city"],result["state"]=next(iter(locations))
    if not result: raise ValueError("No recognizable listing fields. Copy the individual listing text.")
    return result

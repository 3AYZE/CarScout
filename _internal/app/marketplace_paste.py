"""Parse user-selected text locally; no browser, clipboard polling, or network."""
import re
from .marketplace_links import route

MAX_TEXT=60000
AMOUNT=r'\$?\s*\d[\d,]{0,12}(?:\.\d{1,3})?\s*[kK]?'
STATES=set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())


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
    marker=next((i for i,line in enumerate(lines) if re.match(r"^\s*(?:seller.s description|description)\s*(?::|$)",line,re.I)),None)
    header=lines if marker is None else lines[:marker]
    if marker is not None:
        first=re.sub(r"^\s*(?:seller.s description|description)\s*:?\s*","",lines[marker],flags=re.I)
        result["description"]="\n".join([first]+lines[marker+1:]).strip()
    titles=set(); prices=set(); miles=set(); locations=set()
    for raw in header:
        line=raw.strip()
        title=re.sub(r"^vehicle title\s*:\s*|^title\s*:\s*","",line,flags=re.I)
        if re.match(r"^(?:19|20)\d{2}\s+",title) and len(title)<=500:
            y,m,n,t=identify(title)
            if y and n in known_models(m): titles.add(title)
        price=re.fullmatch(r"(?:advertised price|listed price|price)\s*:\s*("+AMOUNT+r"|free)|(\$\s*"+AMOUNT.lstrip(r'\$?')+r"|free)",line,re.I)
        if price: prices.add(parse_input(next(g for g in price.groups() if g is not None)))
        mileage=re.fullmatch(r"(?:mileage|odometer|vehicle miles|driven)\s*:?\s*("+AMOUNT+r")\s*(?:miles|mi)?",line,re.I)
        if mileage: miles.add(parse_input(mileage.group(1)))
        loc=re.fullmatch(r"(?:location\s*:\s*|listed in\s+)?([A-Za-z][A-Za-z .'\-]{0,70}),\s*([A-Za-z]{2})",line,re.I)
        if loc and loc.group(2).upper() in STATES: locations.add((loc.group(1).strip(),loc.group(2).upper()))
    if len(titles)>1: raise ValueError("Multiple vehicle titles found. Copy one listing at a time.")
    if titles: result["title"]=next(iter(titles))
    if len(prices)==1: result["price"]=str(next(iter(prices)))
    if len(miles)==1: result["miles"]=str(next(iter(miles)))
    if len(locations)==1: result["city"],result["state"]=next(iter(locations))
    if not result: raise ValueError("No recognizable listing fields. Copy the individual listing text.")
    return result

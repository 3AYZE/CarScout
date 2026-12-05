"""Conservative deterministic validation for user-supplied marketplace listings.

No requests, AI, cookies, credentials or background collection. Seller statements
are not independently verified. Ambiguous listings must not enter inventory.
"""
import re

US_STATES=frozenset("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())

PART=r'body\s*kit|bumper|headlights?|tail\s*lights?|wheels?|rims?|engine|transmission|exhaust|spoiler|fenders?|hood|doors?|seats?|tires?'
NUM=r'\d[\d,]*(?:\.\d+)?\s*[kK]?'

def number(s):
    s=s.replace(',','').strip().lower()
    return round(float(s.rstrip('k').strip())*(1000 if s.endswith('k') else 1))

def analyze(title,desc,price,miles=None,status='available'):
    from datetime import date
    if len(title)>500 or len(desc)>50000: return ('review','Listing text too long',None,None)
    if price is not None and (type(price) is not int or price<0): return ('review','Invalid advertised price',None,None)
    if miles is not None and (type(miles) is not int or not 0<=miles<=500000): return ('review','Invalid advertised mileage',None,None)
    t=title.lower()
    d=desc.lower().replace('’',"'").replace('–','-').replace('—','-')
    d=re.sub(r'\b(\d+(?:\.\d+)?)\s+grand\b',r'\1k',d)
    x=t+'\n'+d
    def hit(pattern,txt=x): return bool(re.search(pattern,txt,re.I))
    def review(reason): return ('review',reason,None,None)
    def reject(reason): return ('reject',reason,None,None)
    if status.lower() in ('sold','ended','pending','unavailable','expired','deleted','reserved') or hit(r'\b(?:already sold|sold yesterday|sold already|sale pending|no longer available|no longer for sale|currently reserved|pending pickup|listing expired)\b'):
        return reject('Unavailable')
    positive=re.sub(r'\b(?:not parting out|not a part[- ]out)\b','',x)
    if hit(r'\b(?:parting out|part[- ]out|rolling chassis|bare shell|shell only|wanted|looking to buy)\b',positive):
        return reject('Not a complete vehicle')
    if hit(r'\b(?:die[ -]?cast|hot wheels|rc car|radio.controlled|scale model|model kit|toy car|poster|wall art|digital download|car cover|key fob|owner.s manual|repair manual|vinyl wrap kit|rental service|detailing service|transport service|gaming pc|laptop|phone case|smartphone)\b',t):
        return reject('Not a full-size vehicle')
    if hit(r'\b(?:take over (?:my |the )?(?:payments|loan|lease)|assume (?:my |the )?(?:loan|lease)|payment takeover|lease transfer|lease assumption|reservation slot|allocation only|order slot|raffle (?:ticket|entry)|giveaway entry|auction bid|current bid|starting bid|opening bid)\b'):
        return reject('Not a fixed-price outright sale')
    if hit(r'\b(?:picture only|photo only|not an actual car|not selling (?:the |a |my )?car|parts car only|no car included|vehicle not included)\b'):
        return reject('Not an actual car sale')
    mixed_purchase=hit(r'\b(?:or buy for|purchase for|buy outright for)\s*\$',d)
    if not mixed_purchase and hit(r'\b(?:for rent|rent to own|rental only|lease takeover|turo rental|not for sale)\b|\$\s*'+NUM+r'\s*(?:/|per\s+)(?:day|week)\b'):
        return reject('Rental or not for sale')
    if hit(r'\b(?:trade only|trades only|swap only|no cash offers|not selling|looking to trade)\b'):
        return reject('Trade only or no cash sale')
    if hit(r'\b(?:'+PART+r')\b',t) and not hit(r'\b(?:with|w/|has|new)\s+(?:an?\s+|aftermarket\s+|carbon\s+|custom\s+)?(?:'+PART+r')\b',t):
        return reject('Part title')
    if hit(r'\b(?:selling|for sale)\s+(?:my\s+|a\s+|the\s+)?(?:'+PART+r')\b|\b(?:'+PART+r')\s+(?:only|for sale)\b',d):
        return reject('Part description')
    if hit(r'\b(?:replica|kit car|tribute build|clone)\b',t) or hit(r'\b(?:not (?:a |an )?(?:real|genuine|original) (?:m[2345]|amg|hellcat|shelby|type r|gt[234])|(?:m[2345]|amg|hellcat|shelby|type r|gt[234]) clone|replica build|rebadged as|base model disguised as)\b',d):
        return review('Vehicle identity or trim not established')
    title_text=re.sub(r'\b(?:not (?:a )?(?:salvage|rebuilt|flood|branded) title|no (?:salvage|rebuilt|flood|branded) title|never (?:salvaged|rebuilt|flooded|totaled))\b','',x)
    if hit(r'\b(?:salvage(?:d)? title|rebuilt title|flood title|branded title|junk title|non[- ]repairable title|certificate of destruction|parts only title|previously (?:salvaged|rebuilt|totaled)|prior (?:salvage|rebuilt|total loss)|was (?:a )?salvage|title wash(?:ed|ing)?|clean title after (?:salvage|rebuild|total loss)|insurance (?:total loss|write.off)|(?:has|had|was) (?:been )?(?:totaled|flooded))\b',title_text):
        return review('Reported title or total-loss history')
    if hit(r'\b(?:no title|title missing|lost title|bill of sale only|title not in (?:my|seller.s) name|open title|title jumping|title (?:is )?(?:pending|unavailable)|no paperwork|lien (?:not released|will be paid after)|bank holds (?:the )?title|still owe|owe (?:the bank|on it)|loan balance)\b'):
        return review('Ownership or lien needs verification')
    if hit(r'\b(?:odometer (?:rollback|rolled back|stopped|broken|not working|not accurate|replaced|discrepancy)|mileage (?:unknown|not actual|inaccurate|exempt|discrepancy)|true mileage unknown|tmu|not actual miles|cluster (?:swap|swapped|replaced)|rolled.back miles)\b'):
        return review('Actual chassis mileage not established')
    condition_text=re.sub(r'\bno (?:frame damage|structural damage|flood damage|fire damage|major repairs)\b','',x)
    if hit(r'\b(?:does not run|doesn.t run|non[- ]running|won.t start|no start|needs (?:an? )?(?:engine|motor|transmission|head gasket|major repairs)|blown (?:engine|motor|head gasket)|seized (?:engine|motor)|frame damage|structural damage|airbags deployed|flood damage|fire damage|for parts or repair)\b',condition_text):
        return review('Reported major condition issue')
    if hit(r'\b(?:wire transfer only|gift cards? only|crypto only|pay (?:a |the )?deposit before (?:seeing|viewing|inspection)|deposit required before (?:seeing|viewing|inspection)|no in.person inspection|cannot (?:show|inspect) (?:the )?car|shipping only|seller is overseas)\b'):
        return review('Transaction risk needs verification')
    if hit(r'\b(?:price (?:is )?(?:after|with) (?:a |your |the )?(?:trade.in|rebate|tax credit|financing|incentives|trade)|(?:must|required to) finance|with approved credit only|financing required|financing only|(?:cash|out.the.door) price (?:varies|on request)|price (?:does not|doesn.t) include (?:the )?(?:mandatory|dealer|reconditioning|destination)|(?:plus|excluding|not including) (?:a |the )?(?:\$[\d,.]+\s*)?(?:mandatory |dealer |doc(?:umentation)? |reconditioning |destination |market adjustment )?(?:fee|fees|add.ons)|mandatory (?:add.ons|dealer fees|packages)|price excludes (?:dealer fees|mandatory fees)|(?:price|amount) (?:is )?(?:remaining balance|equity only)|(?:pay|price) (?:the )?difference|price per (?:wheel|piece|part)|price for (?:a |the )?deposit|plus payoff|cash plus trade|plus (?:your |a |the )?trade(?:[ -]in)?|price (?:is )?in canadian dollars|cad only|price (?:is )?in pesos)\b|\+\s*(?:mandatory |dealer |doc(?:umentation)? |reconditioning )?fees\b',d):
        return review('Conditional or incomplete cash purchase price')
    if hit(r'\b(?:both cars|both vehicles|each car|each vehicle|multiple cars available|several cars available|price (?:is )?for (?:one|each)|prices (?:start|starting) (?:at|from)|starting at\s*\$|from\s*\$\s*\d)\b',d):
        return review('Listing scope ambiguous')
    year_match=re.search(r'\b(?:19\d{2}|20\d{2})\b',t)
    if not year_match or not 1900<=int(year_match.group())<=date.today().year+1:
        return review('Vehicle year not established')
    d=re.sub(r'\b(?:was|previously|originally)\s*\$?\s*'+NUM+r'\s*[,;]?\s*(?:but\s+)?(?:now|reduced to|down to)\s*(?=\$?\s*\d)','actual price ',d)
    d=re.sub(r'\b(?:price reduced to|reduced price|new asking price|current asking price|current price|price firm at|my lowest price is|actual asking price|true price|real asking price|correct asking price|my asking price|buy it for|take it for|i want)\s*(?:is\s*)?[:=]?\s*(?=\$?\s*\d)','actual price ',d)
    price_label=r'(?:actual(?: selling| sale| purchase)? price|real price|correct price|full(?: cash| purchase| selling)? price|total(?: cash| purchase| selling)? price|cash price|sale price|purchase price|price for (?:the )?(?:whole|entire) (?:car|vehicle)|asking price|asking|will take|or buy for|purchase for|buy outright for|selling (?:it |the car |my car )?for|for sale for|price is)'
    amount=r'(?P<amount>'+NUM+r')(?!\d|[,.]\d)\b'
    periodic=r'^\s*(?:/\s*(?:mo(?:nth)?|wk|week|day)|per\s+(?:month|week|day)|(?:a|each)\s+(?:month|week|day)|monthly|weekly|daily|down\b|(?:as (?:a )?)?(?:deposit|down payment|fee|payment)\b)'
    actuals=set()
    for m in re.finditer(r'\b'+price_label+r'\s*(?:is\s*)?[:=]?\s*\$?\s*'+amount,d):
        if not re.search(periodic,d[m.end():]) and not re.search(r'\b(?:not|never)\s*$',d[max(0,m.start()-15):m.start()]):
            actuals.add(number(m.group('amount')))
    for m in re.finditer(r'(?:^|[\n;])\s*\$\s*'+amount+r'\s*(?:obo|firm|cash(?: only)?|negotiable)?\s*(?=$|[\n;])',d):
        actuals.add(number(m.group('amount')))
    for m in re.finditer(r'\$\s*'+amount+r'\s*(?:obo|firm|negotiable)\b',d):
        if not re.search(r'\b(?:deposit|down payment|repair|parts?|wheels?|fees?|monthly payment)\s*[:=]?\s*$',d[max(0,m.start()-35):m.start()]):
            actuals.add(number(m.group('amount')))
    if len(actuals)>1: return review('Conflicting explicit purchase prices')
    actual=next(iter(actuals),None)
    unclear=hit(r'\b(?:down payment|deposit|monthly|per month|down\b|biweekly payments?|weekly payments?|monthly installment|message for price|contact for price|call for price|dm for price|inbox for price|pm for price|ask for price|price on request|price in dm|price tbd|price not listed|price (?:is )?(?:a )?placeholder|price (?:is )?(?:not real|for attention|fake|not accurate)|ignore (?:the )?(?:listed|advertised) price|not (?:the )?(?:actual|real) price|listed price (?:is )?(?:wrong|incorrect)|price for clicks|price to get attention|facebook made me put a price|fb made me put a price|make me an offer|best offer only|offers only|inquire for price|contact for pricing)\b|/mo\b',d)
    if actual is None and unclear: return review('No clear full purchase price')
    free_claim=hit(r'\b(?:genuinely free|no payment required|giving (?:the car|it) away(?: for free)?|free car|(?:car|vehicle|it) is free|free to (?:a )?good home|free,? must (?:tow|pick up)|free of charge)\b') or bool(re.fullmatch(r'free[.! ]*',d.strip())) or hit(r'\bfree\s+(?:19\d{2}|20[0-3]\d)\b',t)
    free_conditions=hit(r'\b(?:trade|deposit|fees?|with purchase|free delivery|free shipping|free inspection|not free|free (?:if|when|after)|just pay|only pay|pay (?:for )?(?:shipping|transport) upfront)\b')
    if free_claim and not free_conditions and ((price is not None and price>0) or (actual is not None and actual>0)):
        return review('Conflicting free and paid prices')
    if actual is not None and actual in (1,123,1234,999999):
        return review('Explicit price resembles a placeholder')
    if actual is not None and actual>0: p=actual
    elif free_claim and not free_conditions and (price in (None,0) or actual==0): p=0
    elif actual==0 or price in (None,0,1,123,1234,999999): return review('Missing or placeholder price')
    else: p=price
    if type(p) is not int or p<0 or p>10000000: return review('Invalid price')
    body=re.search(r'('+NUM+r')\s*(?:miles|mi)?\s*(?:on\s+(?:the\s+)?)?(?:body|chassis|odometer|car)\b',d)
    generic=re.findall(r'('+NUM+r')\s*(?:miles|mi)\b',d)
    body_values={number(m.group(1)) for m in re.finditer(r'('+NUM+r')\s*(?:miles|mi)?\s*(?:on\s+(?:the\s+)?)?(?:body|chassis|odometer|car)\b',d)}
    if len(body_values)>1: return review('Conflicting chassis mileage')
    if body:
        dm=number(body.group(1))
        if miles is not None and miles!=dm: return review('Conflicting mileage')
        miles=dm
    elif len(generic)==1 and not hit(r'\b(?:engine|motor|transmission|tires?|wheels?|battery|warranty|oil change|since rebuild)\b',d):
        dm=number(generic[0])
        if miles is not None and miles!=dm: return review('Conflicting mileage')
        miles=dm
    elif len(set(generic))>1 and not body:
        return review('Multiple mileage values')
    elif not generic and not hit(r'\b(?:engine|motor|transmission|tires?|wheels?|battery|warranty|oil change|since rebuild)\b',d):
        km=re.findall(r'('+NUM+r')\s*km\b',d)
        if len(km)==1:
            dm=round(number(km[0])/1.609344)
            if miles is not None and abs(miles-dm)>1: return review('Conflicting mileage')
            miles=dm
    if miles is not None and not 0<=miles<=500000: return review('Unusual mileage')
    return ('accept','Seller-reported vehicle sale candidate',p,miles)

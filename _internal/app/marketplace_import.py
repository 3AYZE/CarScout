"""In-window, user-initiated Facebook listing import. No automated collection."""
import re
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlsplit
import webbrowser

from .marketplace_validation import analyze, number
from .models import VehicleListing
from .vehicle_identity import split_vehicle_title, known_models


def listing_url(raw):
    u=urlsplit(raw.strip())
    m=re.fullmatch(r"/marketplace/item/([0-9]+)/?",u.path)
    if u.scheme!="https" or u.netloc.lower() not in {"facebook.com","www.facebook.com","m.facebook.com"} or not m:
        raise ValueError("Use the full Facebook Marketplace item URL.")
    return "https://www.facebook.com/marketplace/item/"+m.group(1)+"/",m.group(1)


def parse_input(raw):
    raw=raw.strip().lower()
    if not raw: return None
    if raw=="free": return 0
    if not re.fullmatch(r"\$?\s*\d[\d,]*(?:\.\d+)?\s*k?",raw):
        raise ValueError("Enter a numeric amount, or leave it empty if absent.")
    return number(raw.lstrip("$"))


def build_candidate(url,title,description,price,mileage,city,state):
    url,key=listing_url(url)
    if not description.strip():
        raise ValueError("Paste the complete description (or explicitly enter 'No description provided').")
    if len(title)>500 or len(description)>50000:
        raise ValueError("Listing text is too long.")
    status,reason,actual,miles=analyze(title,description,price,mileage)
    if status!="accept":
        return None,reason
    year,make,model,trim=split_vehicle_title(title)
    if not year or make=="Unknown" or model not in known_models(make):
        return None,"Vehicle make/model could not be matched confidently."
    if actual==0:
        return None,"Free vehicle candidate ($0). Confirm directly; kept out of paid-car rankings."
    if miles is None:
        return None,"Mileage missing; current CarScout model requires actual vehicle mileage."
    if not city.strip() or not re.fullmatch(r"[A-Za-z]{2}",state.strip()):
        return None,"Enter the actual vehicle city and two-letter state from the listing."
    return VehicleListing(id="facebook:"+key,year=year,make=make,model=model,trim=trim,
        price=actual,mileage=miles,city=city.strip(),state=state.strip().upper(),
        source="Facebook Marketplace",source_url=url,source_links={"Facebook Marketplace":url},
        availability_status="Seller listing — unverified",fuel_grade="",
        condition_notes="User-imported listing; seller claims and availability are not independently verified.\n"+description,
        data_sources={"price":"reported","mileage":"reported","year":"reported","make":"reported","model":"reported"}),reason


def mount(parent, app, palette):
    panel=ttk.Frame(parent,style="Card.TFrame",padding=10)
    panel.grid(row=1,column=0,columnspan=4,sticky="ew",pady=(8,0))
    panel.columnconfigure(1,weight=1)
    panel.columnconfigure(3,weight=1)
    fields={}
    for label,key,r,c in [("Listing URL","url",1,0),("Vehicle title","title",2,0),("Advertised price","price",3,0),("Vehicle miles","miles",3,2),("City","city",4,0),("State","state",4,2)]:
        ttk.Label(panel,text=label).grid(row=r,column=c,sticky="w",padx=(0,6),pady=2)
        e=ttk.Entry(panel)
        e.grid(row=r,column=c+1,columnspan=3 if key in ("url","title") else 1,sticky="ew",pady=2)
        fields[key]=e
    ttk.Label(panel,text="Paste listing details from Facebook. No automatic scanning.").grid(row=0,column=0,columnspan=3,sticky="w")
    ttk.Button(panel,text="Open Marketplace",command=lambda:webbrowser.open("https://www.facebook.com/marketplace/category/vehicles/")).grid(row=0,column=3,sticky="e")
    ttk.Label(panel,text="Full description").grid(row=5,column=0,sticky="nw",pady=4)
    description=tk.Text(panel,height=5,wrap="word",background=palette["SURFACE"],foreground=palette["TEXT"],insertbackground=palette["TEXT"])
    description.grid(row=5,column=1,columnspan=3,sticky="ew",pady=4)
    result=tk.StringVar(value="Only qualified listings can enter CarScout. Verify seller claims separately.")
    ttk.Label(panel,textvariable=result,wraplength=640).grid(row=7,column=0,columnspan=4,sticky="w")
    def submit():
        try:
            vals={k:v.get() for k,v in fields.items()}
            v,reason=build_candidate(vals["url"],vals["title"],description.get("1.0","end-1c"),parse_input(vals["price"]),parse_input(vals["miles"]),vals["city"],vals["state"])
            if v is None:
                result.set("Not imported: "+reason)
                return
            app.imported=[old for old in app.imported if old.id!=v.id]+[v]
            app.rerank_results()
            result.set("Imported: "+str(v.year)+" "+v.make+" "+v.model+" — $"+format(v.price,",")+". Seller-reported; existing filters still apply.")
        except (ValueError,OverflowError) as exc:
            result.set(str(exc))
    ttk.Button(panel,text="Validate & import",style="Primary.TButton",command=submit).grid(row=6,column=1,sticky="w",pady=4)
    ttk.Button(panel,text="Close",command=panel.destroy).grid(row=6,column=3,sticky="e")
    return panel

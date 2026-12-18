"""In-window, user-initiated Facebook listing import. No automated collection."""
import re
import csv
from dataclasses import dataclass
from pathlib import Path
from datetime import date
import tkinter as tk
from tkinter import ttk, filedialog
from .marketplace_links import route, BROWSE_URL
import webbrowser

from .marketplace_validation import US_STATES, analyze, number
from .models import VehicleListing
from .vehicle_identity import split_vehicle_title, known_models


def listing_url(raw):
    match=route(raw)
    if match is None or match[0]!="item":
        raise ValueError("Use an individual Facebook Marketplace item URL, not a category or search page.")
    url=match[1]
    return url,url.rstrip("/").rsplit("/",1)[-1]


def parse_input(raw):
    raw=raw.strip().lower()
    if not raw: return None
    if raw=="free": return 0
    if not re.fullmatch(r"\$?\s*\d[\d,]*(?:\.\d+)?\s*k?",raw):
        raise ValueError("Enter a numeric amount, or leave it empty if absent.")
    value=number(raw.lstrip("$"))
    if not 0<=value<=10000000: raise ValueError("Amount outside supported range.")
    return value


@dataclass(frozen=True)
class ImportOutcome:
    status: str
    reason: str
    url: str
    title: str
    price: int | None = None
    mileage: int | None = None
    vehicle: VehicleListing | None = None


def identify(title):
    title=re.sub(r'(\b(?:19|20)\d{2}\s+BMW\s+)(M?[234578]\d{2}[ide](?:\s*xDrive)?)(?=\s|$)',
        lambda m:m[1]+re.search(r'[234578]',m[2]).group()+" Series "+m[2],title,flags=re.I)
    return split_vehicle_title(title)


def inspect_candidate(url,title,description,price,mileage,city,state):
    url,key=listing_url(url)
    if not description.strip():
        raise ValueError("Paste the complete description (or explicitly enter 'No description provided').")
    if len(title)>500 or len(description)>50000:
        raise ValueError("Listing text is too long.")
    status,reason,actual,miles=analyze(title,description,price,mileage)
    if status!="accept":
        return ImportOutcome(status,reason,url,title)
    year,make,model,trim=identify(title)
    if not year or not 1900<=year<=date.today().year+1 or make=="Unknown" or model not in known_models(make):
        return ImportOutcome("review","Vehicle make/model could not be matched confidently.",url,title,actual,miles)
    if actual==0:
        return ImportOutcome("review","Free vehicle candidate ($0). Confirm directly; excluded from paid-car rankings.",url,title,0,miles)
    if miles is None:
        return ImportOutcome("review","Mileage missing; verify actual chassis mileage before ranking.",url,title,actual,None)
    if not city.strip() or state.strip().upper() not in US_STATES:
        return ImportOutcome("review","Enter the vehicle city and a valid U.S. state abbreviation.",url,title,actual,miles)
    from .evidence import disclosed_issues
    vehicle=VehicleListing(id="facebook:"+key,year=year,make=make,model=model,trim=trim,
        price=actual,mileage=miles,city=city.strip(),state=state.strip().upper(),
        source="Facebook Marketplace",source_url=url,source_links={"Facebook Marketplace":url},
        availability_status="Seller listing — unverified",fuel_grade="",
        condition_notes="User-imported listing; seller claims and availability are not independently verified.\n"+description,
        repair_issues=disclosed_issues(description),
        data_sources={"price":"reported","mileage":"reported","year":"reported","make":"reported","model":"reported"})
    return ImportOutcome("accept",reason,url,title,actual,miles,vehicle)


def build_candidate(url,title,description,price,mileage,city,state):
    outcome=inspect_candidate(url,title,description,price,mileage,city,state)
    return outcome.vehicle,outcome.reason


CSV_FIELDS=("url","title","description","price","mileage","city","state")
MAX_IMPORT_BYTES=8*1024*1024
MAX_BATCH_ROWS=500


def read_batch(path):
    """Read a local, explicitly selected file; never contact Facebook."""
    path=Path(path)
    if path.stat().st_size>MAX_IMPORT_BYTES:
        raise ValueError("CSV exceeds the 8 MiB safety limit; split it into smaller files.")
    outcomes={}
    invalid=[]
    with path.open(encoding="utf-8-sig",newline="") as stream:
        reader=csv.DictReader(stream)
        if not reader.fieldnames or not set(CSV_FIELDS).issubset(reader.fieldnames):
            raise ValueError("CSV columns required: "+", ".join(CSV_FIELDS))
        for index,row in enumerate(reader):
            if index>=MAX_BATCH_ROWS:
                raise ValueError("CSV exceeds 500 listings; split into smaller files.")
            try:
                if None in row or any(row.get(k) is None for k in CSV_FIELDS):
                    raise ValueError("Malformed CSV row.")
                v=inspect_candidate(row["url"],row["title"],row["description"],parse_input(row["price"]),parse_input(row["mileage"]),row["city"],row["state"])
                outcomes[v.url]=v
            except (ValueError,OverflowError) as exc:
                invalid.append((reader.line_num,str(exc)))
                try:
                    url,_=listing_url(row.get("url") or "")
                    outcomes[url]=ImportOutcome("review",str(exc),url,(row.get("title") or "")[:500])
                except ValueError: pass
    return list(outcomes.values()),invalid


def apply_outcomes(app,outcomes):
    by_url={v.source_url:v for v in app.imported if v.source=="Facebook Marketplace"}
    other=[v for v in app.imported if v.source!="Facebook Marketplace"]
    review=getattr(app,"_marketplace_review",{})
    for item in outcomes:
        by_url.pop(item.url,None)
        review.pop(item.url,None)
        if item.vehicle is not None:
            by_url[item.url]=item.vehicle
        elif item.status=="review":
            review[item.url]=item
    app._marketplace_review=review
    app.imported=other+list(by_url.values())
    app.rerank_results()


def configure_route(panel,kind,url):
    fields=panel._marketplace_fields
    result=panel._marketplace_result
    if kind=="item":
        current=route(fields["url"].get())
        if current!=("item",url):
            for entry in fields.values(): entry.delete(0,"end")
            panel._marketplace_description.delete("1.0","end")
            fields["url"].insert(0,url)
        panel._marketplace_browse_url=BROWSE_URL
        result.set("Item URL ready. The browser connector fills the details automatically, or use Paste listing after copying the text.")
        fields["title"].focus_set()
    else:
        panel._marketplace_browse_url=url
        result.set("This is a browsing page, not one vehicle. Click Open Marketplace, choose a vehicle, then copy its item URL and details here. Automatic Facebook access is not supported.")
        fields["url"].focus_set()


def fill_details(panel, parsed):
    """Fill the import form from details read by the browser connector."""
    fields=panel._marketplace_fields
    for key,entry in fields.items():
        if key=="url": continue
        entry.delete(0,"end")
        entry.insert(0,parsed.get(key,""))
    panel._marketplace_description.delete("1.0","end")
    panel._marketplace_description.insert("1.0",parsed.get("description",""))
    panel._marketplace_result.set("Check the imported details, then select Add listing."
                                 if parsed else
                                 "Details were not found on the page. Use Paste listing to copy them manually.")

def mount(parent, app, palette, *, on_close=None):
    panel=ttk.Frame(parent,style="Card.TFrame",padding=10)
    panel.grid(row=0,column=0,columnspan=4,sticky="ew",padx=12,pady=12)
    panel.columnconfigure(1,weight=1)
    panel.columnconfigure(3,weight=1)
    fields={}
    panel._marketplace_fields=fields
    panel._marketplace_browse_url=BROWSE_URL
    for label,key,r,c in [("Listing URL","url",1,0),("Vehicle title","title",2,0),("Advertised price","price",3,0),("Vehicle miles","miles",3,2),("City","city",4,0),("State","state",4,2)]:
        ttk.Label(panel,text=label).grid(row=r,column=c,sticky="w",padx=(0,6),pady=2)
        e=ttk.Entry(panel)
        e.grid(row=r,column=c+1,columnspan=3 if key in ("url","title") else 1,sticky="ew",pady=2)
        fields[key]=e
    toolbar=ttk.Frame(panel,style="Card.TFrame")
    toolbar.grid(row=0,column=0,columnspan=4,sticky="ew",pady=(0,9))
    ttk.Label(toolbar,text="Open one listing in your browser with the connector on, and the details fill automatically. You can also copy and paste the text here.",
              background=palette["SURFACE"],foreground=palette["TEXT"],wraplength=550,
              justify="left").pack(anchor="w",pady=(0,8))
    ttk.Button(toolbar,text="Open Facebook ↗",command=lambda:webbrowser.open(panel._marketplace_browse_url)).pack(side="left")
    ttk.Button(toolbar,text="Paste listing",style="Primary.TButton",command=lambda:paste_listing()).pack(side="left",padx=7)
    ttk.Button(toolbar,text="Import CSV",command=lambda:batch()).pack(side="right")
    ttk.Label(panel,text="Full description").grid(row=5,column=0,sticky="nw",pady=4)
    description=tk.Text(panel,height=5,wrap="word",background=palette["SURFACE"],foreground=palette["TEXT"],insertbackground=palette["TEXT"])
    description.grid(row=5,column=1,columnspan=3,sticky="ew",pady=4)
    panel._marketplace_description=description
    result=tk.StringVar(value="Review the details before importing. Include the listing link if it was not copied.")
    ttk.Label(panel,textvariable=result,wraplength=640).grid(row=7,column=0,columnspan=4,sticky="w")
    review_tree=ttk.Treeview(panel,columns=("title","price","mileage","reason"),show="headings",height=3)
    for col,width in (("title",165),("price",70),("mileage",75),("reason",270)):
        review_tree.heading(col,text=col.title())
        review_tree.column(col,width=width,stretch=col=="reason")
    review_heading=ttk.Label(panel,text="Needs review (not ranked)",background=palette["SURFACE"],foreground=palette["TEXT"])
    review_heading.grid(row=8,column=0,columnspan=4,sticky="w",pady=(8,0))
    review_tree.grid(row=9,column=0,columnspan=4,sticky="ew",pady=4)
    review_urls={}
    def refresh_review():
        review_tree.delete(*review_tree.get_children())
        review_urls.clear()
        for i,item in enumerate(getattr(app,"_marketplace_review",{}).values()):
            iid=str(i);review_urls[iid]=item.url
            review_tree.insert("","end",iid=iid,values=(item.title,"-" if item.price is None else "$"+format(item.price,","),"-" if item.mileage is None else format(item.mileage,","),item.reason))
        if review_urls:
            review_heading.grid()
            review_tree.grid()
        else:
            review_heading.grid_remove()
            review_tree.grid_remove()
    def open_review(_event=None):
        selected=review_tree.selection()
        if selected: webbrowser.open(review_urls[selected[0]])
    review_tree.bind("<Double-1>",open_review)
    def submit():
        try:
            vals={k:v.get() for k,v in fields.items()}
            item=inspect_candidate(vals["url"],vals["title"],description.get("1.0","end-1c"),parse_input(vals["price"]),parse_input(vals["miles"]),vals["city"],vals["state"])
            apply_outcomes(app,[item])
            refresh_review()
            if item.vehicle is not None:
                hidden = bool(hasattr(app, "_current_result_keys") and
                              app._vehicle_key(item.vehicle) not in app._current_result_keys)
                result.set("Added: "+item.title+" — $"+format(item.price,",")+
                           (". Current search filters hide it." if hidden else ". Find it in the results."))
            else:
                result.set(("Needs review: " if item.status=="review" else "Not imported: ")+item.reason)
        except (ValueError,OverflowError) as exc:
            result.set(str(exc))
    def batch():
        path=filedialog.askopenfilename(parent=panel,filetypes=[("CSV files","*.csv")])
        if not path: return
        try:
            outcomes,invalid=read_batch(path)
            apply_outcomes(app,outcomes);refresh_review()
            counts={key:sum(x.status==key for x in outcomes) for key in ("accept","review","reject")}
            result.set("Imported %d · Review %d · Rejected %d · Invalid rows %d"%(counts["accept"],counts["review"],counts["reject"],len(invalid)))
        except (OSError,ValueError,OverflowError,csv.Error) as exc:
            result.set(str(exc))
    def paste_listing():
        from .marketplace_paste import extract
        try:
            parsed=extract(panel.clipboard_get())
            # Keep the existing URL only when pasted text provides no URL and
            # the form is otherwise empty. Never mix two previous snapshots.
            if "url" not in parsed and not any(fields[k].get().strip() for k in fields if k!="url") and not description.get("1.0","end-1c").strip():
                current=route(fields["url"].get())
                if current and current[0]=="item": parsed["url"]=current[1]
            for key,entry in fields.items():
                entry.delete(0,"end")
                entry.insert(0,parsed.get(key,""))
            description.delete("1.0","end")
            description.insert("1.0",parsed.get("description",""))
            result.set("Check the pasted details, then select Add listing." if parsed.get("url") else
                       "Paste the Facebook listing link above, then review and add the listing.")
            if not parsed.get("url"):
                fields["url"].focus_set()
        except (ValueError,OverflowError,tk.TclError) as exc:
            result.set("Cannot paste listing: "+str(exc))
    panel._marketplace_paste=paste_listing
    panel._marketplace_submit=submit
    panel._marketplace_result=result
    panel._marketplace_review_tree=review_tree
    ttk.Button(panel,text="Add listing",style="Primary.TButton",command=submit).grid(row=6,column=1,sticky="w",pady=4)
    ttk.Button(panel,text="Close",command=on_close or panel.destroy).grid(row=6,column=3,sticky="e")
    refresh_review()
    return panel

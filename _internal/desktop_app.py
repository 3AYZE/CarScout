from __future__ import annotations

import io
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from pathlib import Path
from typing import Optional
import webbrowser

import requests
from PIL import Image, ImageTk, ImageOps

from app.models import SearchFilters, VehicleListing
from app.providers.live import LiveInventoryProvider
from app.providers.web_import import import_listing
from app.providers.price_reference import PriceReferenceEngine, apply_reference, reference_key
from app.research_catalog import catalog_key, market_key
from app.bundled_prices import TABLES, BASE_ONLY
from app.vehicle_identity import normalize_model_trim, is_known_discontinued, MODEL_FAMILIES, known_models, canonical_make
from app.vehicle_options import BODY_OPTIONS, CATEGORY_OPTIONS, FUEL_OPTIONS, DRIVE_OPTIONS, TRANSMISSION_OPTIONS, OPTION_FIELDS, body_style, fuel_type, drivetrain, transmission
from app.evidence import merge, market_estimates, fresh, new_price_fresh
from app.scoring import score, CURRENT_YEAR, deal_value_label, comparable_reference
from app import store, bulk_catalog, updater, owned_catalog
from app.connector_export import save_connector_zip
from app.build_info import VERSION, BUILD

APP_NAME = "CarScout Free"
APP_VERSION = VERSION + (f" · Build {BUILD}" if BUILD else " · Development")

BG = "#F4F6F8"
SURFACE = "#FFFFFF"
SURFACE_ALT = "#EEF2F5"
TEXT = "#17212B"
MUTED = "#65717D"
BORDER = "#D9E0E6"
ACCENT = "#2563EB"
GOOD = "#15803D"
WARN = "#B45309"
DANGER = "#B91C1C"
UNKNOWN = "#6B7280"
NAV_ACTIVE = "#E8F0FF"
LIGHT = {k:globals()[k] for k in ("BG","SURFACE","SURFACE_ALT","TEXT","MUTED","BORDER","ACCENT","GOOD","WARN","DANGER","UNKNOWN","NAV_ACTIVE")}
DARK = dict(zip(LIGHT, ("#10151D","#19222E","#222E3D","#E6EDF5","#A5B3C4","#374555","#75A7FF","#63D49B","#F5BD72","#FF8787","#A0AABC","#293D59")))

def set_palette(theme):
    palette=DARK if theme=="dark" else LIGHT
    old={k:globals()[k] for k in palette}
    globals().update(palette)
    return {old[k].lower():palette[k] for k in palette}


# Keep only a responsive working set in memory/UI. Search sources can discover more
# inventory over repeated refreshes without CarScout ever rendering/enriching thousands
# of vehicles at once.
ACTIVE_RESULT_LIMIT = 250
CANDIDATE_POOL_LIMIT = 360
CACHE_SCAN_LIMIT = 600
PRICE_REFERENCE_LIMIT = 20
PRICE_REFERENCE_SEARCHING_LIMIT = 8
FILTER_STATE_SETTING = "find_filters_v1"
FILTER_SAVE_DEBOUNCE_MS = 250

DEFAULT_BRAND_PREFS = {make: "neutral" for make in MODEL_FAMILIES}


def money(v: Optional[float | int]) -> str:
    return "-" if v is None else f"${int(v):,}"


def number(v: Optional[float | int]) -> str:
    return "-" if v is None else f"{int(v):,}"


def state_text(v) -> str:
    if v is None or (isinstance(v, str) and v.strip().lower() in {"", "unknown", "unverified", "not verified", "unavailable", "not available", "not found", "no data", "n/a"}):
        return "-"
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return str(v)


def displayed_value(v, b) -> str:
    label=deal_value_label(v,b)
    # Keep estimates internally, but only show supported comparative ratings.
    return "-" if label=="Unverified" or label.startswith("Est. ") else label


def displayable_msrp(value, confidence):
    # A sourced base or close-match figure is data, not an unknown price.
    return value if value is not None and value>0 and confidence in {"verified","close","model_base"} else None


def listing_source_links(v: VehicleListing) -> dict[str, str]:
    links = dict(v.source_links or {})
    if v.source and v.source_url:
        links.setdefault(v.source, v.source_url)
    return {str(k): str(val) for k, val in links.items() if k and val}


def listing_source_text(v: VehicleListing) -> str:
    names = list(listing_source_links(v))
    if not names and v.source:
        names = [v.source]
    if not names:
        return "-"
    return " + ".join(names[:3]) + (f" +{len(names)-3}" if len(names) > 3 else "")


def rec_color(rec: str) -> str:
    if rec in {"STRONG BUY", "BUY"}:
        return GOOD
    if rec in {"NEGOTIATE", "INSPECT FIRST", "CONSIDER WITH CAUTION", "VALUE CHECK"}:
        return WARN
    if rec in {"AVOID", "EXCLUDED", "BUY NEW INSTEAD", "POOR VALUE", "HISTORY CONFLICT"}:
        return DANGER
    return UNKNOWN


def block_combo_wheel(widget):
    """Readonly choices change only when the user deliberately selects one.

    Tk/ttk Combobox widgets otherwise cycle values when the pointer is over them and
    the mouse wheel moves, which is especially easy to trigger while scrolling a page.
    """
    widget.bind("<MouseWheel>", lambda _e: "break")
    widget.bind("<Button-4>", lambda _e: "break")
    widget.bind("<Button-5>", lambda _e: "break")
    return widget


class ScrollFrame(ttk.Frame):
    def __init__(self, parent, *args, surface: bool = False, border: bool = False, **kwargs):
        style = "Top.TFrame" if surface else "Bg.TFrame"
        kwargs.setdefault("style", style)
        super().__init__(parent, *args, **kwargs)
        bg = SURFACE if surface else BG
        self.canvas = tk.Canvas(
            self, bg=bg, highlightthickness=1 if border else 0,
            highlightbackground=BORDER, highlightcolor=BORDER,
        )
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, style=style)
        self.inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        # Wheel routing walks widget parents until it finds this owner. This keeps the
        # filter column scrollable even when the pointer is over entries/checkbuttons.
        self._scroll_frame_owner = self
        self.inner._scroll_frame_owner = self
        self.canvas._scroll_frame_owner = self

    def _on_inner(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event):
        self.canvas.itemconfigure(self.inner_id, width=event.width)


class AsyncPhoto(ttk.Frame):
    """Debounced thumbnails; at most two downloads across the application."""

    _bytes_cache: dict[tuple, bytes] = {}
    _cache_order: list[tuple] = []
    _cache_limit = 48
    _cache_bytes = 0
    _max_cache_bytes = 8 * 1024 * 1024
    _executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="CarScoutPhoto")

    def __init__(self, parent, width=190, height=112, **kwargs):
        super().__init__(parent, style="Top.TFrame", **kwargs)
        self.width = int(width); self.height = int(height)
        self.canvas = tk.Canvas(self, width=self.width, height=self.height, bg=SURFACE_ALT, highlightthickness=0)
        self.canvas.pack()
        self._token = 0
        self._photo = None
        self._poll_id = None
        self._start_id = None
        self._future = None
        self._future_token = -1
        self._wanted = None
        self._shown = None
        self.bind("<Destroy>", self._destroy_photo, add="+")
        self._show_text("No photo")

    def _show_text(self, text: str):
        self.canvas.delete("all")
        self.canvas.create_text(self.width/2, self.height/2, text=text, fill=MUTED, font=("Segoe UI", 9, "bold"), width=self.width-20)

    @classmethod
    def _remember(cls, key, data: bytes):
        if key in cls._bytes_cache:
            cls._cache_bytes -= len(cls._bytes_cache[key])
            cls._cache_order.remove(key)
        cls._bytes_cache[key] = data
        cls._cache_bytes += len(data)
        cls._cache_order.append(key)
        while len(cls._cache_order) > cls._cache_limit or cls._cache_bytes > cls._max_cache_bytes:
            old = cls._cache_order.pop(0)
            cls._cache_bytes -= len(cls._bytes_cache.pop(old))

    @staticmethod
    def _fetch(key):
        url,width,height=key
        with requests.get(url,timeout=(3,5),stream=True,headers={"User-Agent":"Mozilla/5.0 CarScoutFree","Accept":"image/*"}) as r:
            r.raise_for_status()
            data=bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data)>6*1024*1024: raise ValueError("Photo too large")
        # Decode and resize outside Tk; cache only display-sized thumbnails.
        with Image.open(io.BytesIO(data)) as image:
            if image.width*image.height>20000000: raise ValueError("Photo dimensions too large")
            image.draft("RGB",(width,height))
            image.thumbnail((width,height),Image.Resampling.LANCZOS)
            result=io.BytesIO()
            image.convert("RGB").save(result,format="JPEG",quality=85)
            return result.getvalue()

    def load(self, url: str):
        key=(url,self.width,self.height) if url else None
        if key==self._wanted and (self._photo is not None or self._start_id is not None or self._future is not None):
            return
        self._token+=1
        self._wanted=key
        self._shown=None
        self._photo=None
        if self._start_id is not None:
            self.after_cancel(self._start_id);self._start_id=None
        if self._future is not None and self._future.cancel():
            self._future=None
        if not key:
            self._show_text("Photo unavailable");return
        cached=self._bytes_cache.get(key)
        if cached is not None:
            self._remember(key,cached)
            self._apply_bytes(self._token,cached);return
        self._show_text("Loading photo…")
        self._start_id=self.after(120,self._start)

    def _start(self):
        self._start_id=None
        if not self._wanted or self._shown==self._wanted: return
        if self._future is not None:
            # One in-flight task per widget; rapid selections replace the desired key.
            return
        self._future_token=self._token
        self._future_key=self._wanted
        self._future=self._executor.submit(self._fetch,self._future_key)
        if self._poll_id is None: self._poll_id=self.after(60,self._poll)

    def _poll(self):
        self._poll_id=None
        future=self._future
        if future is None: return
        if not future.done():
            self._poll_id=self.after(60,self._poll);return
        self._future=None
        token,key=self._future_token,self._future_key
        try:
            data=future.result()
        except Exception:
            if token==self._token: self._show_text("Photo unavailable")
        else:
            if token==self._token:
                self._remember(key,data)
                self._apply_bytes(token,data)
        if token!=self._token and self._start_id is None: self._start()

    def _apply_bytes(self, token: int, data: bytes):
        if token!=self._token or not self.winfo_exists(): return
        try:
            with Image.open(io.BytesIO(data)) as image:
                self._photo=ImageTk.PhotoImage(image)
            self._shown=self._wanted
            self.canvas.delete("all")
            self.canvas.create_image(self.width/2,self.height/2,image=self._photo,anchor="center")
        except Exception:
            self._show_text("Photo unavailable")

    def _destroy_photo(self,event):
        if event.widget is not self: return
        for timer in (self._poll_id,self._start_id):
            if timer is not None:
                try: self.after_cancel(timer)
                except tk.TclError: pass
        if self._future is not None: self._future.cancel()
        self._future=None
        self._wanted=None


def sorted_vehicle_rows(rows, column, descending=False):
    """Stable numeric/text sort with missing values always last."""
    def value(row):
        v,b=row
        if column=="vehicle": return (v.year,v.make.casefold(),v.model.casefold(),v.trim.casefold())
        if column=="price": return v.price if v.price>0 else None
        if column=="original_msrp": return displayable_msrp(v.original_msrp,v.original_msrp_confidence)
        if column=="latest_new": return displayable_msrp(v.latest_new_price,v.latest_new_price_confidence)
        if column=="mileage": return v.mileage if v.mileage is not None and v.mileage>=0 else None
        if column=="verdict":
            return {"Excellent":3,"Good":2,"Fair":1,"Poor":0}.get(displayed_value(v,b))
        return None
    known=[];missing=[]
    for row in rows:
        k=value(row)
        if k is None: missing.append(row)
        else: known.append((k,row))
    known.sort(key=lambda x:x[0],reverse=descending)
    return [row for _,row in known]+missing


def sorted_saved_rows(rows, column, descending=False):
    """Sort saved-vehicle rows on any visible column; missing values always last."""
    def value(row):
        v, b = row
        if column == "vehicle":
            return (v.year, v.make.casefold(), v.model.casefold(), v.trim.casefold())
        if column == "price":
            return v.price if v.price > 0 else None
        if column == "mileage":
            return v.mileage if v.mileage is not None and v.mileage >= 0 else None
        if column == "score":
            return b.purchase_score if b is not None else None
        if column == "dealer":
            text = (v.dealer or "").strip()
            return text.casefold() if text else None
        if column == "sources":
            text = listing_source_text(v)
            return text.casefold() if text and text != "-" else None
        return None
    known, missing = [], []
    for row in rows:
        k = value(row)
        if k is None:
            missing.append(row)
        else:
            known.append((k, row))
    known.sort(key=lambda x: x[0], reverse=descending)
    return [row for _k, row in known] + missing


class ResultsTable(ttk.Frame):
    """Fast, compact native result table.

    Only one Treeview is used regardless of inventory size. Vehicle photos and deeper
    details are lazy-loaded in the selected-car panel, which avoids the old redraw lag.
    """

    COLUMNS = ("vehicle", "price", "original_msrp", "latest_new", "mileage", "verdict")
    HEADINGS = {
        "vehicle": "Vehicle",
        "price": "Asking price",
        "original_msrp": "Orig. MSRP",
        "latest_new": "New MSRP",
        "mileage": "Mileage",
        "verdict": "Deal rating",
    }
    WIDTHS = {
        "vehicle": 220,
        "price": 92,
        "original_msrp": 115,
        "latest_new": 115,
        "mileage": 82,
        "verdict": 90,
    }

    def __init__(self, parent, app: "CarScoutApp"):
        super().__init__(parent, style="Card.TFrame")
        self.app = app
        self._row_map: dict[str, tuple[VehicleListing, object]] = {}
        self._key_to_iid: dict[str, str] = {}
        self._values: dict[str, tuple] = {}
        self._sort_column = None
        self._sort_descending = False

        wrap = ttk.Frame(self, style="Card.TFrame")
        wrap.pack(fill="both", expand=True)
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(wrap, columns=self.COLUMNS, show="headings", selectmode="browse")
        self.vbar = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.hbar = ttk.Scrollbar(wrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=self.vbar.set, xscrollcommand=self.hbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar.grid(row=1, column=0, sticky="ew")

        self.empty_label = ttk.Label(wrap, background=SURFACE, foreground=TEXT, anchor="center",
                                     justify="center", wraplength=300)
        self.empty_label.place(relx=.5, rely=.43, anchor="center")
        self.hint_label = ttk.Label(self, style="Sub.TLabel", wraplength=325,
                                    padding=(8, 4), justify="left")
        self.hint_label.pack(fill="x")
        self.bind("<Configure>", lambda event: self.hint_label.configure(
            wraplength=max(150, event.width-20)), add="+")

        self._headings = self.HEADINGS
        for col in self.COLUMNS:
            self.tree.heading(col, text=self.HEADINGS[col], command=lambda c=col: self._toggle_sort(c))
            self.tree.column(col, width=self.WIDTHS[col], minwidth=70, anchor="w", stretch=(col == "vehicle"))

        self.tree.tag_configure("good", foreground=GOOD)
        self.tree.tag_configure("warn", foreground=WARN)
        self.tree.tag_configure("danger", foreground=DANGER)
        self.tree.tag_configure("neutral", foreground=TEXT)
        self.tree.bind("<<TreeviewSelect>>", self._selection_changed)
        self.tree.bind("<Double-1>", lambda _e: self._view_selected())
        self.tree.bind("<Return>", lambda _e: self._view_selected())

    def clear(self):
        children = self.tree.get_children("")
        if children:
            self.tree.delete(*children)
        self._row_map.clear()
        self._key_to_iid.clear()
        self._values.clear()
        if hasattr(self.app, "selection_panel"):
            self.app.selection_panel.clear()

    def _row_values(self, v: VehicleListing, b) -> tuple:
        return (
            f"{v.year} {v.make} {v.model} {v.trim}".strip(),
            money(v.price),
            self.app.price_reference_text(v, "original", compact=True),
            self.app.price_reference_text(v, "latest", compact=True),
            f"{number(v.mileage)} mi",
            displayed_value(v, b),
        )

    def _insert_row(self, v: VehicleListing, b) -> None:
        key = self.app._vehicle_key(v)
        iid = "result-" + hashlib.sha256(key.encode()).hexdigest()
        self._row_map[iid] = (v, b)
        self._key_to_iid[key] = iid
        values = self._row_values(v, b)
        self._values[iid] = values
        self.tree.insert("", "end", iid=iid, values=values, tags=("neutral",))

    def update_row(self, v: VehicleListing, b) -> None:
        key = self.app._vehicle_key(v)
        iid = self._key_to_iid.get(key)
        if not iid or iid not in self._row_map:
            return
        self._row_map[iid] = (v, b)
        values = self._row_values(v, b)
        # A background re-score usually leaves most rows identical. Comparing the
        # rendered tuple first avoids rewriting every Treeview item on each refresh.
        if self._values.get(iid) != values:
            self._values[iid] = values
            self.tree.item(iid, values=values, tags=("neutral",))
        if iid in self.tree.selection() and hasattr(self.app, "selection_panel"):
            self.app.selection_panel.set_vehicle(v, b)

    def _toggle_sort(self,column):
        if self._sort_column==column:
            self._sort_descending=not self._sort_descending
        else:
            self._sort_column=column
            self._sort_descending=column=="verdict"
        for col in self.COLUMNS:
            indicator=(" ▼" if self._sort_descending else " ▲") if col==column else ""
            self.tree.heading(col,text=self._headings[col]+indicator)
        self._resort()

    def _apply_order(self, order: list[str]) -> None:
        """Move rows into ``order`` using a local list instead of repeated index scans."""
        current = list(self.tree.get_children(""))
        for index, iid in enumerate(order):
            if index < len(current) and current[index] == iid:
                continue
            self.tree.move(iid, "", index)
            try:
                current.remove(iid)
            except ValueError:
                continue
            current.insert(index, iid)

    def _resort(self):
        if not self._sort_column: return
        rows=sorted_vehicle_rows(list(self._row_map.values()),self._sort_column,self._sort_descending)
        self._apply_order([self._key_to_iid[self.app._vehicle_key(v)] for v,_b in rows])

    def set_rows(self, rows: list[tuple[VehicleListing, object]], preferred_key: str | None = None):
        if self._sort_column: rows=sorted_vehicle_rows(rows,self._sort_column,self._sort_descending)
        wanted={self.app._vehicle_key(v) for v,_ in rows}
        for key,iid in list(self._key_to_iid.items()):
            if key not in wanted:
                self.tree.delete(iid)
                self._row_map.pop(iid,None)
                self._values.pop(iid,None)
                self._key_to_iid.pop(key,None)
        order: list[str] = []
        for v,b in rows:
            key=self.app._vehicle_key(v)
            iid=self._key_to_iid.get(key)
            if iid:
                self.update_row(v,b)
            else:
                self._insert_row(v,b)
                iid=self._key_to_iid[key]
            order.append(iid)
        self._apply_order(order)
        target_iid=self._key_to_iid.get(preferred_key)
        if target_iid and target_iid not in self.tree.selection():
            self.tree.selection_set(target_iid); self.tree.focus(target_iid); self.tree.see(target_iid)
            self._selection_changed()
        else:
            self._select_first_if_needed()

    def append_rows(self, rows: list[tuple[VehicleListing, object]]):
        for v, b in rows:
            self._insert_row(v, b)
        self._resort()
        self._select_first_if_needed()

    def _select_first_if_needed(self):
        if self.tree.selection():
            return
        rows = self.tree.get_children("")
        if rows:
            self.tree.selection_set(rows[0])
            self.tree.focus(rows[0])
            self._selection_changed()

    def selected_row(self):
        selected = self.tree.selection()
        return self._row_map.get(selected[0]) if selected else None

    def _selection_changed(self, _event=None):
        row = self.selected_row()
        if hasattr(self.app, "selection_panel"):
            if row:
                self.app.selected_result_key = self.app._vehicle_key(row[0])
                self.app.selection_panel.set_vehicle(*row)
            else:
                self.app.selection_panel.clear()

    def refresh_selected_actions(self):
        self._selection_changed()

    def _view_selected(self):
        row = self.selected_row()
        if row:
            self.app.show_vehicle(row[0])

    def set_hint(self, text: str, *, empty: bool = False):
        self.hint_label.configure(text="" if empty else text)
        self.empty_label.configure(text=text if empty else "")
        if empty:
            self.empty_label.place(relx=.5, rely=.43, anchor="center")
        else:
            self.empty_label.place_forget()


class SelectionPanel(ttk.Frame):
    """Compact selected-car preview with lazy photo and used-vs-new context."""

    def __init__(self, parent, app: "CarScoutApp"):
        super().__init__(parent, style="Card.TFrame", padding=14)
        self.app = app
        self.vehicle: VehicleListing | None = None
        self.breakdown = None

        head = ttk.Frame(self, style="Top.TFrame")
        head.pack(fill="x")
        self.title_var = tk.StringVar(value="Select a vehicle")
        self.sub_var = tk.StringVar(value="Select a result to see prices, history and listing actions.")
        ttk.Label(head, textvariable=self.title_var, background=SURFACE, foreground=TEXT, font=("Segoe UI", 12, "bold"), wraplength=260).pack(anchor="w")
        ttk.Label(head, textvariable=self.sub_var, background=SURFACE, foreground=MUTED, font=("Segoe UI", 8), wraplength=260).pack(anchor="w", pady=(3, 8))

        self.preview_body = ttk.Frame(self, style="Card.TFrame")
        actions = ttk.Frame(self.preview_body, style="Top.TFrame")
        actions.pack(fill="x", pady=(0, 10))
        self.deal_btn = ttk.Button(actions, text="Open listing ↗", style="Primary.TButton", command=self._deal, state="disabled")
        self.deal_btn.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.save_btn = ttk.Button(actions, text="Save", command=self._save, state="disabled")
        self.save_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.compare_btn = ttk.Button(actions, text="Add to compare", command=self._compare, state="disabled")
        self.compare_btn.grid(row=1, column=1, sticky="ew", padx=(4, 0))
        self.details_btn = ttk.Button(actions, text="Vehicle details", command=self._details, state="disabled")
        self.details_btn.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        actions.columnconfigure(0, weight=1); actions.columnconfigure(1, weight=1)

        self.photo = AsyncPhoto(self.preview_body, width=250, height=138)
        self.photo.pack(fill="x", pady=(0, 10))

        self.meta_var = tk.StringVar(value="")
        ttk.Label(self.preview_body, textvariable=self.meta_var, background=SURFACE, foreground=MUTED, font=("Segoe UI", 8), wraplength=260).pack(anchor="w", pady=(0, 10))

        self._section_title("Price comparison")
        compare = ttk.Frame(self.preview_body, style="Top.TFrame")
        compare.pack(fill="x", pady=(0, 10))
        self.used_var = tk.StringVar(value="-")
        self.original_var = tk.StringVar(value="-")
        self.latest_var = tk.StringVar(value="-")
        self.new_listing_var = tk.StringVar(value="-")
        self.savings_var = tk.StringVar(value="-")
        self._kv_row(compare, "Asking price", self.used_var)
        self._kv_row(compare, "Original sticker price", self.original_var)
        self._kv_row(compare, "Current model MSRP", self.latest_var)
        self._kv_row(compare, "Nearby new asking price", self.new_listing_var)
        self._kv_row(compare, "Price difference", self.savings_var, bold=True)

        self.verdict_var = tk.StringVar(value="-")
        self.reason_var = tk.StringVar(value="")
        verdict = ttk.Frame(self.preview_body, style="Soft.TFrame", padding=10)
        verdict.pack(fill="x", pady=(0, 10))
        ttk.Label(verdict, text="Deal rating", background=SURFACE_ALT, foreground=MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.verdict_label = ttk.Label(verdict, textvariable=self.verdict_var, background=SURFACE_ALT, foreground=TEXT, font=("Segoe UI", 11, "bold"))
        self.verdict_label.pack(anchor="w", pady=(3, 1))
        ttk.Label(verdict, textvariable=self.reason_var, background=SURFACE_ALT, foreground=MUTED, font=("Segoe UI", 8), wraplength=245).pack(anchor="w")

        self._section_title("History")
        self.history_var = tk.StringVar(value="History data appears here.")
        ttk.Label(self.preview_body, textvariable=self.history_var, background=SURFACE, foreground=TEXT, font=("Segoe UI", 8), wraplength=260, justify="left").pack(anchor="w", pady=(0, 10))

        self.sources_var = tk.StringVar(value="Sources: —")
        ttk.Label(self.preview_body, textvariable=self.sources_var, background=SURFACE, foreground=MUTED, font=("Segoe UI", 8), wraplength=260).pack(anchor="w", pady=(0, 10))

        advanced = ttk.Frame(self.preview_body, style="Top.TFrame")
        advanced.pack(fill="x")
        advanced.columnconfigure(0, weight=1)
        self.research_btn = ttk.Button(advanced, text="Research pricing", command=self._research, state="disabled")
        self.research_btn.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.log_btn = ttk.Button(advanced, text="Price research log", command=self._log, state="disabled")
        self.log_btn.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))

    def _section_title(self, text):
        ttk.Label(self.preview_body, text=text, background=SURFACE, foreground=TEXT, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(2, 5))

    def _kv_row(self, parent, key, var, bold=False):
        row = ttk.Frame(parent, style="Top.TFrame")
        row.pack(fill="x", pady=2)
        row.columnconfigure(0, weight=1, uniform="price")
        row.columnconfigure(1, weight=1, uniform="price")
        ttk.Label(row, text=key, background=SURFACE, foreground=MUTED, font=("Segoe UI", 8),wraplength=115).grid(row=0,column=0,sticky="nw")
        ttk.Label(row, textvariable=var, background=SURFACE, foreground=TEXT, font=("Segoe UI", 8, "bold" if bold else "normal"),wraplength=125,justify="right").grid(row=0,column=1,sticky="ne")

    def clear(self):
        self.vehicle = None; self.breakdown = None
        self.preview_body.pack_forget()
        self.title_var.set("Select a vehicle")
        self.sub_var.set("Select a result to see prices, history and listing actions.")
        self.photo.load("")
        self.meta_var.set("")
        self.used_var.set("-"); self.original_var.set("-"); self.latest_var.set("-"); self.new_listing_var.set("-"); self.savings_var.set("-")
        self.verdict_var.set("-"); self.reason_var.set("")
        self.history_var.set("History data appears here.")
        self.sources_var.set("Sources: —")
        for b in (self.details_btn, self.save_btn, self.compare_btn, self.deal_btn, self.research_btn, self.log_btn):
            b.configure(state="disabled")

    def set_vehicle(self, v: VehicleListing, b):
        self.vehicle = v; self.breakdown = b
        if not self.preview_body.winfo_manager():
            self.preview_body.pack(fill="x")
        self.app.ensure_price_reference(v, priority=0)
        b = score(v, self.app.last_search_filters or SearchFilters())
        self.breakdown = b
        self.title_var.set(f"{v.year} {v.make} {v.model} {v.trim}".strip())
        subtitle = " • ".join(x for x in [v.engine, v.drivetrain, v.transmission] if x) or (v.dealer or "Vehicle listing")
        attributes=" · ".join(x for x in (body_style(v),fuel_type(v),drivetrain(v),transmission(v)) if x)
        self.sub_var.set(attributes or subtitle)
        self.photo.load(v.image_url)
        owners = "Owners: -" if v.owners is None else f"{v.owners} owner" + ("" if v.owners == 1 else "s")
        accidents = "Accidents: -" if v.accidents is None else ("No reported accidents" if v.accidents == 0 else f"{v.accidents} reported accident(s)")
        title = "Title: -" if v.title_status == "unknown" else f"{state_text(v.title_status).title()} title"
        self.meta_var.set(f"{number(v.mileage)} mi  •  {title}  •  {owners}  •  {accidents}")
        self.used_var.set(money(v.price))
        self.original_var.set(self.app.price_reference_text(v, "original", compact=True))
        self.latest_var.set(self.app.price_reference_text(v, "latest", compact=True))
        self.new_listing_var.set(self.app.price_reference_text(v, "comparable", compact=True))
        live_new = v.comparable_new_price if new_price_fresh(v) and v.comparable_new_confidence=="verified" else None
        new_reference = live_new or v.latest_new_price or (v.original_msrp if v.original_msrp and v.year >= CURRENT_YEAR else None)
        if new_reference and v.latest_model_match in {"exact", "close"} and (v.comparable_new_confidence if live_new else v.latest_new_price_confidence) in {"verified", "close"}:
            savings = new_reference - v.price - b.repair_high
            pct = savings / new_reference * 100 if new_reference else 0
            basis = "local new" if live_new else "latest MSRP"
            if savings >= 0:
                self.savings_var.set(f"Save {money(savings)} ({pct:.0f}%) vs {basis}")
            else:
                self.savings_var.set(f"Used costs {money(abs(savings))} more")
        else:
            state = self.app.price_reference_state(v)
            self.savings_var.set("-")
        label=displayed_value(v,b)
        self.verdict_var.set("-" if label=="-" else f"{label} · {b.purchase_score:.0f}/100")
        self.verdict_label.configure(foreground=rec_color(b.recommendation))
        if "USED_TOO_CLOSE_TO_NEW" in b.reason_codes:
            reason = "Used price is too close to a comparable new-car reference for its mileage."
        elif getattr(b, "verification_reasons", []):
            reason = "Needs verification: " + ", ".join(b.verification_reasons) + "."
        elif b.cautions:
            reason = b.cautions[0]
        elif b.positives:
            reason = b.positives[0]
        else:
            reason = "Open details for the full score explanation."
        self.reason_var.set(reason if len(reason)<=125 else reason[:122]+"…")
        service = state_text(v.service_records)
        self.history_var.set(f"Owners: {state_text(v.owners)}\nAccidents: {state_text(v.accidents)}\nTitle: {state_text(v.title_status).title()}\nService records: {service}")
        self.sources_var.set(f"Sources: {listing_source_text(v)}")
        self.details_btn.configure(state="normal")
        saved = v.id in getattr(self.app, "saved_ids", ())
        self.save_btn.configure(state="normal", text="Saved ✓" if saved else "Save")
        self.compare_btn.configure(state="normal", text="In compare ✓" if v.id in self.app.compare_ids else "Add to compare")
        self.deal_btn.configure(state="normal" if listing_source_links(v) else "disabled")
        self.log_btn.configure(state="normal")
        pstate = self.app.price_reference_state(v)
        if pstate == "resolving":
            self.research_btn.configure(state="disabled", text="Researching pricing…")
        elif v.original_msrp is not None and v.latest_new_price is not None:
            self.research_btn.configure(state="normal", text="Refresh pricing research")
        else:
            self.research_btn.configure(state="normal", text="Research pricing")

    def _details(self):
        if self.vehicle: self.app.show_vehicle(self.vehicle)
    def _save(self):
        if self.vehicle: self.app.toggle_save(self.vehicle)
    def _compare(self):
        if self.vehicle: self.app.toggle_compare(self.vehicle.id)
    def _research(self):
        if self.vehicle:
            self.research_btn.configure(state="disabled", text="Researching pricing…")
            self.app.force_price_reference(self.vehicle)
    def _log(self):
        if self.vehicle:
            self.app.show_price_research_log(self.vehicle)
    def _deal(self):
        if not self.vehicle: return
        links = listing_source_links(self.vehicle)
        if links:
            webbrowser.open(next(iter(links.values())))


class CarScoutApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} — {APP_VERSION}")
        self.geometry("1460x850")
        self.minsize(1180, 700)
        self.configure(bg=BG)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._update_busy = False
        self._update_cancel = threading.Event()
        self._update_status = tk.StringVar(value="Ready to check for updates.")

        store.init()
        self.saved_ids: set[str] = set()
        self._load_saved_ids()
        self.theme=store.get_setting("theme","dark")
        if self.theme not in ("light","dark"): self.theme="dark"
        set_palette(self.theme)
        self.configure(bg=BG)
        self.provider = LiveInventoryProvider()
        self.price_engine = PriceReferenceEngine()
        self._price_jobs: queue.PriorityQueue = queue.PriorityQueue()
        self._price_ref_inflight: set[str] = set()
        self._price_ref_state: dict[str, str] = {}
        self._price_browser_attempted: set[str] = set()
        self._price_job_seq = 0
        self._auto_price_budget = 0
        self._price_rerank_after_id = None
        self._restore_scroll_after_id = None
        self.imported: list[VehicleListing] = []
        self.current_results: list[tuple[VehicleListing, object]] = []
        self._current_result_keys: set[str] = set()
        self.live_results: list[VehicleListing] = []
        self.search_token = 0
        self.search_in_progress = False
        self.last_source_statuses: list[dict] = []
        self.source_progress: dict[str, int] = {}
        self.last_search_filters: SearchFilters | None = None
        self.compare_ids: set[str] = set()
        self.active_page = "find"
        self.find_state = self._load_persisted_find_state()
        self._filter_save_after_id = None
        self.selected_result_key: str | None = None
        self.find_filter_scroll_y = 0.0
        self._more_filters_open = False
        self._last_search_summary = ""
        self._last_search_failed = False
        self._rerank_on_find = False
        self.ready_state = True
        self._active_scroll_frame = None
        self._render_generation = 0
        self._pending_render_id = None
        self._pending_score_id = None
        self._poll_after_id = None
        self._last_progress_ui = 0.0
        self._closing = False
        self.search_cancel = threading.Event()
        self._ui_events = queue.Queue()
        self._browser_bridge = None
        self._browser_events = queue.Queue(maxsize=1)
        self._browser_generation = 0
        self._browser_listing_url = None
        self._browser_listing_text = ""
        self._browser_pairing_key = store.get_setting("marketplace_browser_pairing", "")
        self._browser_status = tk.StringVar(value="Off. Browse manually or pair the browser connector.")
        self._browser_last_received_var = tk.StringVar(value="None yet")
        self._browser_last_result_var = tk.StringVar(value="No listing received yet.")
        self._catalog_sync_running = False
        self._catalog_auto_attempted = False
        self._catalog_cancel = threading.Event()
        self._catalog_last_refresh = 0.0
        # Counting the bundled catalog parses the shipped seed dataset. Defer it until
        # after the first paint so startup never waits on catalog statistics.
        self.catalog_status_var = tk.StringVar(value="Pricing data: reading local catalog…")
        # Per-filter refresh cycle. Repeating the same search always rechecks page 1
        # for newly listed cars, then rotates through a different bounded page window.
        self._search_cycles: dict[str, int] = {}
        self._last_refresh_new_count = 0
        self.brand_prefs = store.get_setting("brand_preferences", DEFAULT_BRAND_PREFS.copy())
        self.use_brand_prefs = store.get_setting("use_brand_preferences", False)

        self._style()
        self._shell()
        # Two bounded daemon workers enrich MSRP/latest-model references without ever
        # blocking scrolling, search, navigation, or app shutdown.
        for idx in range(2):
            threading.Thread(target=self._price_reference_worker, daemon=True, name=f"CarScoutPriceRef-{idx+1}").start()
        # Exactly one global wheel router for the entire application.
        self.bind_all("<MouseWheel>", self._route_mousewheel, add="+")
        self.show_find()
        # Worker threads only put data in this queue. Tk operations stay on the main
        # thread, avoiding stalls/crashes from calling ``after`` across threads.
        self._poll_after_id = self.after(40, self._poll_ui_events)
        self.after(60, self._refresh_catalog_counts)
        if self._browser_pairing_key:
            self._start_browser_bridge(self._browser_pairing_key)

    def _poll_ui_events(self):
        # Bound work per tick so search batches never starve scroll/paint/close events.
        processed = 0
        try:
            try:
                generation, url, text = self._browser_events.get_nowait()
            except queue.Empty:
                pass
            else:
                if self._browser_bridge and generation == self._browser_generation:
                    self._browser_listing_url = url
                    self._browser_listing_text = text
                    self._browser_last_received_var.set(url + " at " + time.strftime("%H:%M:%S"))
                    details = self._browser_listing_details()
                    if details:
                        self._browser_last_result_var.set("Details read; import form opened.")
                    elif text.strip():
                        self._browser_last_result_var.set("Listing link received, but details were not readable.")
                    else:
                        self._browser_last_result_var.set("Listing link received without details.")
                    existing = getattr(self, "_marketplace_panel", None)
                    form_open = existing is not None and existing.winfo_exists()
                    has_draft = same_listing = False
                    if form_open:
                        fields = existing._marketplace_fields
                        has_draft = any(field.get().strip() for k, field in fields.items() if k != "url")
                        has_draft = has_draft or bool(existing._marketplace_description.get("1.0", "end-1c").strip())
                        same_listing = fields["url"].get().strip() == url
                    if details and (not form_open or not has_draft):
                        self.open_marketplace(("item", url), details)
                        self._dismiss_browser_listing()
                    elif details and same_listing:
                        self._dismiss_browser_listing()
                    elif not self.nav_browser_notice.winfo_manager():
                        self.nav_browser_notice.pack(side="right", padx=(0, 9))
            while processed < 24:
                event = self._ui_events.get_nowait()
                processed += 1
                kind = event[0]
                if kind == "search_batch":
                    _, token, f, batch, source_name = event
                    self._accept_live_batch(token, f, batch, source_name)
                elif kind == "search_done":
                    _, token, f, live, errors, statuses, cancelled = event
                    self._finish_live_search(token, f, live, errors, statuses, cancelled)
                elif kind == "import_done":
                    _, popup, vehicle = event
                    self._finish_import(popup, vehicle)
                elif kind == "import_failed":
                    _, popup, title, detail = event
                    self._fail_work(popup, title, detail)
                elif kind == "catalog_counts":
                    _, total = event
                    self.catalog_status_var.set(
                        f"Pricing data: {int(total):,} available MSRP rows" if total
                        else "Pricing data: built-in catalog only · updates on first search"
                    )
                elif kind == "catalog_progress":
                    _, text, changed = event
                    self.catalog_status_var.set(text)
                    if changed and time.monotonic() - self._catalog_last_refresh > 5:
                        self._catalog_last_refresh = time.monotonic()
                        self._schedule_score_refresh(600)
                elif kind == "catalog_done":
                    _, text = event
                    self._catalog_sync_running = False
                    self.catalog_status_var.set(text)
                    self._schedule_score_refresh(600)
                elif kind == "update_checked":
                    _, result, token, error = event
                    self._update_busy = False
                    self._update_status.set("Check complete." if not error else "Update check could not complete.")
                    if error == "access":
                        self._request_update_access()
                    elif error:
                        messagebox.showerror("CarScout update", error, parent=self)
                    elif result is None:
                        messagebox.showinfo("CarScout update", "You already have the latest available build.", parent=self)
                    else:
                        m, asset = result
                        label = f"Version {m['version']} (build {m['build']})" if m.get("version") else f"Verified build {m['build']}"
                        if messagebox.askyesno("CarScout update", f"{label} is available. Download and restart? Your saved cars and settings stay unchanged.", parent=self):
                            self._download_app_update(m, asset, token)
                elif kind == "update_downloaded":
                    _, stage, m, error = event
                    self._update_busy = False
                    self._update_status.set("Download failed." if error else "Verified download. Restarting…")
                    if error:
                        messagebox.showerror("CarScout update", error, parent=self)
                    else:
                        try:
                            updater.launch_helper(stage, m)
                        except Exception as exc:
                            import shutil
                            shutil.rmtree(stage, ignore_errors=True)
                            messagebox.showerror("CarScout update", str(exc), parent=self)
                        else:
                            self._on_close()
                elif kind == "price_ref_done":
                    _, ref_key, payload = event
                    self._apply_price_reference_result(ref_key, payload)
        except queue.Empty:
            pass
        except Exception:
            import logging
            logging.exception("CarScout UI event failed")
        if self._closing:
            return
        try:
            self._poll_after_id = self.after(40 if processed < 24 else 10, self._poll_ui_events)
        except tk.TclError:
            pass

    def _on_close(self):
        if self._closing:
            return
        try:
            if self.active_page == "find":
                self._capture_find_state()
            self._persist_find_state()
        except Exception:
            pass
        self._closing = True
        if self._browser_bridge:
            self._browser_bridge.close()
            self._browser_bridge = None
        self._update_cancel.set()
        self._catalog_cancel.set()
        self.search_cancel.set()
        self.search_token += 1
        for aid in (self._pending_render_id, self._pending_score_id, self._poll_after_id, self._price_rerank_after_id, self._restore_scroll_after_id, self._filter_save_after_id):
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
        try:
            self.destroy()
        except Exception:
            pass

    def _load_saved_ids(self):
        """Keep saved-state in memory; rapid selection must not re-parse the library."""
        try:
            self.saved_ids = {str(x.get("id")) for x in store.list_saved() if isinstance(x, dict) and x.get("id")}
        except Exception:
            self.saved_ids = set()

    def _refresh_catalog_counts(self):
        """Count the bundled catalog off the UI thread; startup never waits on it."""
        if self._closing:
            return

        def work():
            try:
                counts = dict(bulk_catalog.stats())
                try:
                    counts["CarScout owned"] = owned_catalog.stats()
                except Exception:
                    pass
                total = sum(counts.values())
            except Exception:
                total = 0
            if not self._closing:
                self._ui_events.put(("catalog_counts", total))

        threading.Thread(target=work, daemon=True, name="CarScoutCatalogCounts").start()

    def _cache_results_async(self):
        """Persist the bounded result window off the UI thread."""
        payloads = [v.model_dump() for v in self.live_results]
        if not payloads:
            return

        def work():
            try:
                store.cache_inventory(payloads)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True, name="CarScoutInventoryCache").start()

    def _start_catalog_sync(self, *, manual=False, csv_path=None, token=None):
        if self._catalog_sync_running:
            if manual: messagebox.showinfo("Pricing catalog", "A catalog update is already running in the background.")
            return
        if not manual:
            if self._catalog_auto_attempted: return
            self._catalog_auto_attempted = True
            if time.time() - float(store.get_setting("bulk_catalog_auto_attempt", 0) or 0) < 43200: return
            store.set_setting("bulk_catalog_auto_attempt", time.time())
        if token is None:
            token=os.environ.get("CARSCOUT_GITHUB_TOKEN","")
        self._catalog_sync_running = True
        self._catalog_cancel = threading.Event()
        cancel = self._catalog_cancel
        self.catalog_status_var.set("Updating pricing catalog…")
        def work():
            def progress(text, changed):
                if not cancel.is_set(): self._ui_events.put(("catalog_progress", text, changed))
            try:
                if csv_path:
                    path = Path(csv_path)
                    if path.stat().st_size > bulk_catalog.MAX_BYTES: raise ValueError("CSV file is too large")
                    rows = bulk_catalog.parse_csv(path.read_bytes())
                    if cancel.is_set(): return
                    bulk_catalog.replace_source("Trimslate", rows)
                    successes, errors = 1, []
                else:
                    errors=[]; successes=0
                    try:
                        if owned_catalog.sync(token,cancel.is_set): successes+=1
                    except updater.AccessRequired:
                        if manual: errors.append("CarScout catalog: private repository; use authorized catalog access.")
                    except Exception as exc: errors.append("CarScout catalog: "+str(exc)[:160])
                    if manual and not cancel.is_set():
                        n,errs=bulk_catalog.sync(progress,cancel.is_set,force=False)
                        successes+=n; errors.extend(errs)
                total = sum(bulk_catalog.stats().values()) + owned_catalog.stats()
                text = f"Pricing catalog: {total:,} available MSRP rows · {successes} sources updated"
                if errors: text += f" · {len(errors)} unavailable (existing data retained)"
                # Full errors remain in the catalog update log.
                report = {"checked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "counts": bulk_catalog.stats(), "sources_updated": successes, "errors": errors}
                report_path = Path(store.DB).parent / "catalog_update_log.json"
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            except Exception as e:
                text = f"Pricing update failed: {str(e)[:220]} · previous data retained"
            if not cancel.is_set(): self._ui_events.put(("catalog_done", text))
        threading.Thread(target=work, name="CarScoutCatalogSync", daemon=True).start()

    def _catalog_access(self):
        token=simpledialog.askstring("Catalog access","Optional GitHub read-only Contents token (not saved).",show="*",parent=self)
        if token: self._start_catalog_sync(manual=True,token=token.strip())

    def _import_catalog_csv(self):
        path = filedialog.askopenfilename(title="Import Trimslate MSRP CSV", filetypes=[("CSV files", "*.csv")])
        if path: self._start_catalog_sync(manual=True, csv_path=path)

    def _show_catalog_update_log(self):
        path = Path(store.DB).parent / "catalog_update_log.json"
        try: text = path.read_text(encoding="utf-8")
        except OSError: text = "No completed catalog update yet."
        w = tk.Toplevel(self); w.title("Pricing catalog update log"); w.geometry("740x440"); w.transient(self)
        frame = ttk.Frame(w, padding=12); frame.pack(fill="both", expand=True)
        box = tk.Text(frame, wrap="word"); bar = ttk.Scrollbar(frame, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=bar.set); bar.pack(side="right", fill="y"); box.pack(fill="both", expand=True)
        box.insert("1.0", text); box.configure(state="disabled")
        def copy():
            self.clipboard_clear(); self.clipboard_append(text)
        ttk.Button(w, text="Copy log", command=copy).pack(pady=(0,8))

    # ---------------- MSRP / latest-model reference enrichment ----------------
    def price_reference_state(self, v: VehicleListing) -> str:
        if v.original_msrp is not None and v.latest_new_price is not None:
            return "resolved"
        return self._price_ref_state.get(reference_key(v), "idle")

    @staticmethod
    def _reference_conf_label(conf: str) -> str:
        return {
            "verified": "exact trim",
            "close": "reference / close match",
            "model_base": "model base",
            "unknown": "",
        }.get(conf or "unknown", "")

    def price_reference_text(self, v: VehicleListing, kind: str, *, compact: bool = False) -> str:
        if kind == "original":
            value = v.original_msrp
            conf = v.original_msrp_confidence
            year = v.year
        elif kind == "comparable":
            value = v.comparable_new_price
            conf = v.comparable_new_confidence
            year = v.latest_model_year
        elif kind == "new_equivalent":
            value = v.comparable_new_price if v.comparable_new_price is not None else v.latest_new_price
            conf = v.comparable_new_confidence if v.comparable_new_price is not None else v.latest_new_price_confidence
            year = v.latest_model_year
        else:
            value = v.latest_new_price
            conf = v.latest_new_price_confidence
            year = v.latest_model_year

        if displayable_msrp(value,conf) is not None:
            if compact:
                return ("From " if conf == "model_base" else "~" if conf == "close" else "") + money(value)
            label = money(value)
            if kind in {"latest", "comparable", "new_equivalent"} and year:
                label += f" ({year})"
                if kind in {"latest", "new_equivalent"} and v.latest_model_match == "approximate":
                    label += " · catalog reference"
            conf_label = self._reference_conf_label(conf)
            if conf_label:
                label += f" · {conf_label}"
            return label

        # Progress belongs in the source/status area, not repeated in each cell.
        return "-"

    def ensure_price_reference(self, v: VehicleListing, priority: int = 10):
        # Offline lookup must apply the data, not just mark a complete catalog hit resolved.
        payload = self.price_engine.catalog.get(v)
        if payload:
            apply_reference(v, payload)
        if is_known_discontinued(v.make, v.model, CURRENT_YEAR)[0]:
            v.latest_model_match = "discontinued"
            v.latest_new_price = None
            v.comparable_new_price = None
        key = reference_key(v)
        if key not in self._price_ref_inflight and self._price_ref_state.get(key) not in {"unavailable", "partial"}:
            self._price_ref_state[key] = ("resolved" if v.original_msrp and v.latest_new_price else
                                          "idle")

    def force_price_reference(self, v: VehicleListing):
        """Explicit user-requested extended research for one selected vehicle."""
        key = reference_key(v)
        if key in self._price_ref_inflight:
            return
        if len(self._price_ref_inflight) >= 2:
            messagebox.showinfo("Price research", "Two research jobs are active. Try again when one completes.")
            if hasattr(self, "selection_panel") and self.selection_panel.vehicle is v:
                self.selection_panel.set_vehicle(v, score(v, self.last_search_filters or SearchFilters()))
            return
        self._price_ref_state.pop(key, None)
        self._price_browser_attempted.discard(key)
        try:
            probe=v.model_copy(deep=True)
            probe.make,probe.model,probe.trim=normalize_model_trim(probe.make,probe.model,probe.trim)
            store.clear_research_components(catalog_key(probe))
        except Exception:
            pass
        # Clear displayed references so the result is visibly refreshed from the local
        # catalog/research engine rather than silently reusing a stale row value.
        self._price_ref_state[key] = "resolving"
        self._price_job_seq += 1
        self._price_ref_inflight.add(key)
        self._price_browser_attempted.add(key)
        self._price_jobs.put((-10, self._price_job_seq, key, v.model_dump()))
        if self.active_page == "find" and hasattr(self, "selection_panel") and self.selection_panel.vehicle is v:
            self.selection_panel.set_vehicle(v, score(v, self.last_search_filters or SearchFilters(brand_preferences=self.brand_prefs if self.use_brand_prefs else {})))

    def _clear_pending_price_reference_jobs(self):
        """Drop queued enrichment work from a previous result window.

        At most two requests may already be running; those are harmless and daemonized.
        Everything else is removed so repeated Search/refresh clicks cannot build a long
        background queue that makes the app feel busy long after the results changed.
        """
        drained: list[str] = []
        while True:
            try:
                _priority, _seq, key, _payload = self._price_jobs.get_nowait()
                drained.append(key)
            except queue.Empty:
                break
        for key in drained:
            self._price_ref_inflight.discard(key)
            if self._price_ref_state.get(key) == "resolving":
                self._price_ref_state.pop(key, None)

    def _schedule_price_references(self, *, searching: bool = False):
        if searching or self._closing or self.ready_state or self.search_cancel.is_set() or not self._auto_price_budget or self._price_ref_inflight:
            return
        for v,b in self.current_results[:24]:
            key=reference_key(v)
            if b.excluded or self._price_ref_state.get(key) in {"resolving","resolved","partial","unavailable"}:
                continue
            if not self.price_engine.can_schedule(v):
                continue
            self._auto_price_budget-=1
            self._price_job_seq+=1
            self._price_ref_inflight.add(key)
            self._price_ref_state[key]="resolving"
            self._price_jobs.put((20,self._price_job_seq,key,v.model_dump()))
            break

    def _price_reference_worker(self):
        while not self._closing:
            try:
                _priority, _seq, key, payload = self._price_jobs.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                vehicle = VehicleListing.model_validate(payload)
                # Browser-assisted price lookup is reserved for explicitly selected or
                # compared vehicles (priority 0-1). Bulk result enrichment stays direct
                # and lightweight so MSRP fallback never recreates the old search lag.
                result = self.price_engine.resolve(
                    vehicle, allow_browser=(_priority <= 1), force=(_priority <= -10)
                )
                result["market_scope"] = market_key(vehicle)
            except Exception as exc:
                result = {"status": "unavailable", "error": str(exc)}
            if not self._closing:
                self._ui_events.put(("price_ref_done", key, result))

    def _apply_price_reference_result(self, ref_key: str, payload: dict):
        self._price_ref_inflight.discard(ref_key)
        status = str(payload.get("status", "unavailable"))
        if status in {"resolved", "cached"}:
            self._price_ref_state[ref_key] = "resolved"
        elif status == "partial":
            self._price_ref_state[ref_key] = "partial"
        else:
            self._price_ref_state[ref_key] = "unavailable"

        def scoped(v):
            return {k: val for k,val in payload.items() if not k.startswith("comparable_new_") or payload.get("market_scope") == market_key(v)}

        # VehicleListing objects in current_results usually share identity with live_results,
        # but matching by configuration also updates cached/imported copies safely.
        for collection in (self.live_results, self.imported):
            for v in collection:
                if reference_key(v) == ref_key:
                    apply_reference(v, scoped(v))

        filters = self.last_search_filters or SearchFilters(
            brand_preferences=self.brand_prefs if self.use_brand_prefs else {}
        )
        updated: list[tuple[VehicleListing, object]] = []
        changed_rows: list[tuple[VehicleListing, object]] = []
        removed = False
        for v, b in self.current_results:
            if reference_key(v) == ref_key:
                apply_reference(v, scoped(v))
                b = score(v, filters)
                changed_rows.append((v, b))
            if b.excluded:
                removed = True
                continue
            updated.append((v, b))
        self.current_results = updated
        self._current_result_keys = {self._vehicle_key(v) for v, _b in updated}

        if self.active_page == "find" and hasattr(self, "results_table"):
            if removed:
                self.render_results()
            else:
                for v, b in changed_rows:
                    self.results_table.update_row(v, b)

        # Price references can materially change Value and BUY NEW INSTEAD. Re-rank only
        # after a short quiet period to avoid the table jumping for every single response.
        if changed_rows:
            if self._price_rerank_after_id is not None:
                try:
                    self.after_cancel(self._price_rerank_after_id)
                except Exception:
                    pass
            try:
                self._price_rerank_after_id = self.after(1200, self._rerank_after_price_references)
            except tk.TclError:
                self._price_rerank_after_id = None
        if self.active_page == "find":
            self._schedule_price_references(searching=self.search_in_progress)

    def _rerank_after_price_references(self):
        self._price_rerank_after_id = None
        if self._closing:
            return
        filters = self.last_search_filters or SearchFilters(
            brand_preferences=self.brand_prefs if self.use_brand_prefs else {}
        )
        # Refill from the candidate pool when an enriched listing is excluded.
        self.current_results = self._score_and_sort(self.live_results + self.imported, filters)
        self._current_result_keys = {self._vehicle_key(v) for v, _b in self.current_results}
        if self.active_page == "find":
            self.render_results()

    def _route_mousewheel(self, event):
        # Route wheel input to the scrollable panel under the pointer. Walking the
        # widget ancestry makes the filter bar scroll even over entries/checkbuttons.
        widget = getattr(event, "widget", None)
        frame = None
        try:
            while widget is not None:
                owner = getattr(widget, "_scroll_frame_owner", None)
                if owner is not None:
                    frame = owner
                    break
                widget = getattr(widget, "master", None)
            if frame is not None and frame.winfo_exists() and frame.winfo_ismapped():
                delta = int(-1 * (event.delta / 120)) if event.delta else 0
                if delta:
                    frame.canvas.yview_scroll(delta, "units")
                    return "break"
        except Exception:
            pass
        return None

    def _style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Bg.TFrame", background=BG)
        style.configure("Top.TFrame", background=SURFACE)
        style.configure("Card.TFrame", background=SURFACE, relief="solid", borderwidth=1)
        style.configure("Soft.TFrame", background=SURFACE_ALT, relief="flat", borderwidth=0)
        style.configure("TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Top.TLabel", background=SURFACE, foreground=TEXT)
        style.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 22, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 10))
        style.configure("CardTitle.TLabel", background=SURFACE, foreground=TEXT, font=("Segoe UI", 14, "bold"))
        style.configure("CardPrice.TLabel", background=SURFACE, foreground=TEXT, font=("Segoe UI", 13, "bold"))
        style.configure("Meta.TLabel", background=SURFACE, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Section.TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 12, "bold"))
        style.configure("Primary.TButton", padding=(14, 8), background=ACCENT, foreground="white", borderwidth=0)
        style.map("Primary.TButton", background=[("active", "#1D4ED8")])
        style.configure("Nav.TButton", padding=(14, 10), background=SURFACE, foreground=TEXT, borderwidth=0)
        style.configure("NavActive.TButton", padding=(14, 10), background=NAV_ACTIVE, foreground=ACCENT, borderwidth=0)
        style.configure("TButton", padding=(10, 7), font=("Segoe UI", 9))
        style.configure("TEntry", padding=7)
        style.configure("TCombobox", padding=6)
        style.configure("Treeview", rowheight=38, background=SURFACE, fieldbackground=SURFACE, foreground=TEXT, borderwidth=0)
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"),background=SURFACE_ALT,foreground=TEXT,relief="flat")
        style.map("Treeview.Heading",background=[("pressed",NAV_ACTIVE),("active",SURFACE_ALT)],foreground=[("pressed",TEXT),("active",TEXT)])
        style.configure(".",background=SURFACE,foreground=TEXT,bordercolor=BORDER,lightcolor=SURFACE,darkcolor=SURFACE,troughcolor=BG,fieldbackground=SURFACE_ALT)
        style.configure("TButton",background=SURFACE_ALT,foreground=TEXT)
        style.configure("TCheckbutton",background=SURFACE,foreground=TEXT)
        style.configure("TEntry",fieldbackground=SURFACE_ALT,foreground=TEXT,insertcolor=TEXT)
        style.configure("TCombobox",fieldbackground=SURFACE_ALT,foreground=TEXT,arrowcolor=TEXT)
        style.map("TCombobox",fieldbackground=[("readonly",SURFACE_ALT)],foreground=[("readonly",TEXT)],selectbackground=[("readonly",SURFACE_ALT)],selectforeground=[("readonly",TEXT)])
        style.map("TButton",background=[("disabled",BG),("active",NAV_ACTIVE)],foreground=[("disabled",MUTED)])
        style.map("Primary.TButton",background=[("disabled",SURFACE_ALT),("active","#1D4ED8")],foreground=[("disabled",MUTED),("!disabled","#FFFFFF" if self.theme=="light" else "#10151D")])
        style.map("Treeview",background=[("selected",NAV_ACTIVE)],foreground=[("selected",TEXT)])
        style.configure("Vertical.TScrollbar",background=SURFACE_ALT,troughcolor=BG,arrowcolor=TEXT)
        self.option_add("*TCombobox*Listbox.background",SURFACE_ALT)
        self.option_add("*TCombobox*Listbox.foreground",TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground",NAV_ACTIVE)
        self.option_add("*TCombobox*Listbox.selectForeground",TEXT)
        self.option_add("*Text.background",SURFACE)
        self.option_add("*Text.foreground",TEXT)
        self.option_add("*Text.insertBackground",TEXT)

    def _change_theme(self,theme):
        if theme not in ("light","dark") or theme==self.theme: return
        self.theme=theme
        store.set_setting("theme",theme)
        mapping=set_palette(theme)
        self._style()
        def recolor(w):
            for attr in ("background","foreground","highlightbackground","highlightcolor","insertbackground","selectbackground","selectforeground","disabledforeground"):
                try:
                    value=str(w.cget(attr)).lower()
                    if value in mapping: w.configure(**{attr:mapping[value]})
                except tk.TclError: pass
            if isinstance(w,tk.Canvas):
                for item in w.find_all():
                    if w.type(item)=="text":
                        value=str(w.itemcget(item,"fill")).lower()
                        if value in mapping: w.itemconfigure(item,fill=mapping[value])
            if isinstance(w,ttk.Treeview):
                for tag in ("good","warn","danger","neutral"):
                    try:
                        value=str(w.tag_configure(tag,"foreground")).lower()
                        if value in mapping: w.tag_configure(tag,foreground=mapping[value])
                    except tk.TclError: pass
            for child in w.winfo_children(): recolor(child)
        recolor(self)
        self.configure(bg=BG)


    def _shell(self):
        self.top = ttk.Frame(self, style="Top.TFrame", padding=(22, 12))
        self.top.pack(fill="x")
        ttk.Label(self.top, text="CARSCOUT", background=SURFACE, foreground=ACCENT, font=("Segoe UI", 15, "bold")).pack(side="left", padx=(0, 26))
        self.nav_find = ttk.Button(self.top, text="Find Cars", style="NavActive.TButton", command=self.show_find)
        self.nav_find.pack(side="left")
        self.nav_saved = ttk.Button(self.top, text="Saved", style="Nav.TButton", command=self.show_saved)
        self.nav_saved.pack(side="left", padx=(4, 0))
        self.nav_marketplace = ttk.Button(self.top, text="Facebook Marketplace", style="Nav.TButton",
                                          command=self.open_marketplace)
        self.nav_marketplace.pack(side="left", padx=(4, 0))
        self.nav_settings = ttk.Button(self.top, text="Settings", style="Nav.TButton", command=self.show_settings)
        self.nav_settings.pack(side="right")
        self.nav_browser_notice = ttk.Frame(self.top, style="Top.TFrame")
        self.nav_browser_listing = ttk.Button(self.nav_browser_notice, text="Review Facebook listing",
                                               command=self._review_browser_listing)
        self.nav_browser_listing.pack(side="left")
        self.nav_browser_dismiss = ttk.Button(self.nav_browser_notice, text="Dismiss",
                                              command=self._dismiss_browser_listing)
        self.nav_browser_dismiss.pack(side="left", padx=(4, 0))
        self.body = ttk.Frame(self, style="Bg.TFrame")
        self.body.pack(fill="both", expand=True)

    def _clear_body(self):
        for w in self.body.winfo_children():
            w.destroy()

    def _set_nav(self, page: str):
        self.active_page = page
        self.nav_find.configure(style="NavActive.TButton" if page == "find" else "Nav.TButton")
        self.nav_saved.configure(style="NavActive.TButton" if page == "saved" else "Nav.TButton")
        self.nav_settings.configure(style="NavActive.TButton" if page == "settings" else "Nav.TButton")

    # ---------------- Find Cars ----------------
    def _default_find_state(self) -> dict:
        # Truly clean first-run defaults. Persistence is layered on top by
        # _load_persisted_find_state; nothing restrictive is silently enabled.
        return {
            "query": "",
            "location": str(store.get_setting("search_location", "")),
            "radius": str(store.get_setting("search_radius", "50")),
            "min_price": "", "max_price": "", "min_year": "", "max_mileage": "",
            "min_mpg": "", "clean_title": False, "no_structural": False,
            "allow_fleet": True, "max_acc": "Any", "max_owners": "Any",
            "verified_history": False, "rank": "Best overall",
            "make": "Any", "model": "Any", **{k:"Any" for k in OPTION_FIELDS},
        }

    def _load_persisted_find_state(self) -> dict:
        defaults = self._default_find_state()
        saved = store.get_setting(FILTER_STATE_SETTING, {})
        if not isinstance(saved, dict):
            return defaults
        # Only known keys are restored. This keeps old settings compatible when filters
        # are renamed/removed in later versions.
        for key in list(defaults):
            if key in saved:
                defaults[key] = saved[key]
        return defaults

    def _persist_find_state(self):
        if not isinstance(getattr(self, "find_state", None), dict):
            return
        store.set_setting(FILTER_STATE_SETTING, dict(self.find_state))
        # Keep the legacy location/radius keys in sync for source adapters and users
        # upgrading from older CarScout builds.
        store.set_setting("search_location", self.find_state.get("location", ""))
        store.set_setting("search_radius", self.find_state.get("radius", "50"))

    def _schedule_filter_persist(self, *_args):
        if self._closing or self.active_page != "find":
            return
        if self._filter_save_after_id is not None:
            try:
                self.after_cancel(self._filter_save_after_id)
            except Exception:
                pass
        def save_now():
            self._filter_save_after_id = None
            if self._closing or self.active_page != "find":
                return
            try:
                self._capture_find_state()
                self._persist_find_state()
            except Exception:
                pass
        self._filter_save_after_id = self.after(FILTER_SAVE_DEBOUNCE_MS, save_now)

    def _install_filter_autosave(self):
        # Every visible search/filter control persists automatically. Users should be
        # able to close the app or visit Saved/Settings and return to exactly the same
        # search without needing a separate Save Filters action.
        vars_to_watch = [
            self.query_var, self.location_var, self.radius_var, self.min_price_var,
            self.max_price_var, self.min_year_var, self.max_mileage_var, self.min_mpg_var,
            self.clean_title_var, self.no_structural_var, self.allow_fleet_var,
            self.verified_history_var, self.max_acc_var, self.max_owners_var, self.rank_var,
            self.make_var,self.model_var,*self.option_vars.values(),
        ]
        for var in vars_to_watch:
            try:
                var.trace_add("write", self._schedule_filter_persist)
            except Exception:
                pass

    def _capture_find_state(self):
        if self.active_page != "find":
            return
        names = (
            "query_var", "location_var", "radius_var", "min_price_var", "max_price_var",
            "min_year_var", "max_mileage_var", "min_mpg_var", "max_acc_var",
            "max_owners_var", "rank_var",
        )
        if not all(hasattr(self, n) for n in names):
            return
        self.find_state.update({
            "query": self.query_var.get(), "location": self.location_var.get(),
            "radius": self.radius_var.get(), "min_price": self.min_price_var.get(),
            "max_price": self.max_price_var.get(), "min_year": self.min_year_var.get(),
            "max_mileage": self.max_mileage_var.get(), "min_mpg": self.min_mpg_var.get(),
            "max_acc": self.max_acc_var.get(), "max_owners": self.max_owners_var.get(),
            "rank": self.rank_var.get(),
            "make": self.make_var.get(), "model": self.model_var.get(),
            **{k:v.get() for k,v in self.option_vars.items()},
            "clean_title": bool(self.clean_title_var.get()),
            "no_structural": bool(self.no_structural_var.get()),
            "allow_fleet": bool(self.allow_fleet_var.get()),
            "verified_history": bool(self.verified_history_var.get()),
        })
        try:
            y = self.filter_sidebar.canvas.yview()
            if y:
                self.find_filter_scroll_y = float(y[0])
        except Exception:
            pass
        try:
            row = self.results_table.selected_row()
            if row:
                self.selected_result_key = self._vehicle_key(row[0])
        except Exception:
            pass

    def _restore_find_state(self):
        st = self.find_state
        self.query_var.set(st.get("query", "")); self.location_var.set(st.get("location", ""))
        self.radius_var.set(st.get("radius", "50")); self.min_price_var.set(st.get("min_price", ""))
        self.max_price_var.set(st.get("max_price", "")); self.min_year_var.set(st.get("min_year", ""))
        self.max_mileage_var.set(st.get("max_mileage", "")); self.min_mpg_var.set(st.get("min_mpg", ""))
        self.clean_title_var.set(bool(st.get("clean_title", False))); self.no_structural_var.set(bool(st.get("no_structural", False)) )
        self.allow_fleet_var.set(bool(st.get("allow_fleet", True))); self.max_acc_var.set(st.get("max_acc", "Any"))
        self.max_owners_var.set(st.get("max_owners", "Any")); self.verified_history_var.set(bool(st.get("verified_history", False)))
        self.rank_var.set(st.get("rank", "Best overall"))
        self.make_var.set(st.get("make","Any")); self._refresh_model_choices()
        self.model_var.set(st.get("model","Any"))
        for k,var in self.option_vars.items(): var.set(st.get(k,"Any"))
        try:
            if self._restore_scroll_after_id is not None:
                try:
                    self.after_cancel(self._restore_scroll_after_id)
                except Exception:
                    pass
            def _restore_scroll():
                self._restore_scroll_after_id = None
                if self._closing:
                    return
                try:
                    if self.filter_sidebar.winfo_exists() and self.filter_sidebar.canvas.winfo_exists():
                        self.filter_sidebar.canvas.yview_moveto(self.find_filter_scroll_y)
                except (tk.TclError, AttributeError):
                    pass
            self._restore_scroll_after_id = self.after_idle(_restore_scroll)
        except Exception:
            self._restore_scroll_after_id = None

    def show_find(self):
        if self.active_page == "find":
            self._capture_find_state()
        self._clear_body(); self._set_nav("find")
        outer = ttk.Frame(self.body, style="Bg.TFrame", padding=(18, 14, 18, 16))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=0, minsize=250)
        outer.columnconfigure(1, weight=1)
        outer.columnconfigure(2, weight=0, minsize=320)
        outer.rowconfigure(1, weight=1)

        # Put the required field beside the primary action, not in the filter pane.
        topbar = ttk.Frame(outer, style="Bg.TFrame")
        topbar.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(14, 0), pady=(0, 10))
        topbar.columnconfigure(0, weight=2, uniform="search")
        topbar.columnconfigure(1, weight=1, uniform="search")
        self.location_var = tk.StringVar()
        self.max_price_var = tk.StringVar()
        self.query_var = tk.StringVar()
        ttk.Label(topbar, text="City and state (e.g. Las Vegas, NV)", style="Sub.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 3))
        ttk.Label(topbar, text="Max price (optional)", style="Sub.TLabel").grid(
            row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 3))
        self.location_entry = ttk.Entry(topbar, textvariable=self.location_var, font=("Segoe UI", 10))
        self.location_entry.grid(row=1, column=0, sticky="ew")
        max_price = ttk.Entry(topbar, textvariable=self.max_price_var)
        max_price.grid(row=1, column=1, sticky="ew", padx=(8, 0))
        self.search_button = ttk.Button(topbar, text="Search cars", style="Primary.TButton", command=self.run_search)
        self.search_button.grid(row=1, column=2, padx=(9, 0), sticky="ew")

        ttk.Label(topbar, text="Vehicle or keyword (optional)", style="Sub.TLabel").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(7, 3))
        query = ttk.Entry(topbar, textvariable=self.query_var)
        query.grid(row=3, column=0, columnspan=2, sticky="ew")
        for field in (self.location_entry, max_price, query):
            field.bind("<Return>", lambda _e: self.run_search())
        ttk.Button(topbar, text="Paste listing link", command=self.import_url).grid(
            row=3, column=2, padx=(9, 0), sticky="ew")

        self.search_feedback = tk.StringVar()
        self.search_feedback_label = ttk.Label(topbar, textvariable=self.search_feedback,
                                               style="Sub.TLabel", foreground=DANGER, wraplength=520)
        self.search_feedback_label.grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.search_feedback_label.grid_remove()
        self.location_var.trace_add("write", self._clear_search_feedback)
        self.max_price_var.trace_add("write", self._clear_search_feedback)

        # Left: compact, independently scrollable filters.
        sidebar = ScrollFrame(outer, surface=True, border=True)
        self.filter_sidebar = sidebar
        sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        sidebar.configure(width=250)
        sidebar.grid_propagate(False)
        sidebar.pack_propagate(False)
        sidebar.canvas.configure(width=230)
        filter_content = ttk.Frame(sidebar.inner, style="Top.TFrame", padding=(14, 12))
        filter_content.pack(fill="both", expand=True)
        self._build_filters(filter_content)

        # Center: status + source visibility + fast native table.
        center = ttk.Frame(outer, style="Bg.TFrame")
        center.grid(row=1, column=1, sticky="nsew", padx=(14, 12))
        center.columnconfigure(0, weight=1)
        center.rowconfigure(2, weight=1)

        status_card = ttk.Frame(center, style="Card.TFrame", padding=(12, 9))
        status_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        status_card.columnconfigure(0, weight=1)
        self.result_count = ttk.Label(status_card, text="Ready", background=SURFACE, foreground=TEXT, font=("Segoe UI", 11, "bold"))
        self.result_count.grid(row=0, column=0, sticky="w")
        self.search_status = ttk.Label(status_card, text="Search dealership and local listings, or import a listing.",
                                       background=SURFACE, foreground=MUTED, font=("Segoe UI", 8), wraplength=315)
        self.search_status.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(5, 0))
        status_card.bind("<Configure>", lambda event: self.search_status.configure(
            wraplength=max(130, event.width-26)), add="+")
        self.source_status_button = ttk.Button(status_card, text="Source status", command=self.show_source_status)
        self.source_status_button.grid(row=0, column=3, sticky="e", padx=(8, 0))
        ttk.Label(status_card, text="Rank by", background=SURFACE, foreground=MUTED, font=("Segoe UI", 8)).grid(row=0, column=4, sticky="e", padx=(12, 5))
        self.rank_var = tk.StringVar(value="Best overall")
        rank = block_combo_wheel(ttk.Combobox(status_card, textvariable=self.rank_var, state="readonly", width=15,
                            values=["Best for you", "Best overall", "Best value", "Most reliable", "Lowest cost", "Best MPG"]))
        rank.grid(row=0, column=5, sticky="e")
        rank.bind("<<ComboboxSelected>>", lambda _e: self.rerank_results())
        self.rank_picker = rank

        source_card = ttk.Frame(center, style="Soft.TFrame", padding=(10, 7))
        source_card.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(source_card, text="Sources", background=SURFACE_ALT, foreground=TEXT, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.source_summary_var = tk.StringVar(value="TrueCar • Cars.com • Autotrader • Local dealers")
        sources = ttk.Label(source_card, textvariable=self.source_summary_var, background=SURFACE_ALT,
                            foreground=MUTED, font=("Segoe UI", 8), wraplength=310)
        sources.pack(side="left", padx=(8, 0))
        source_card.bind("<Configure>", lambda event: sources.configure(
            wraplength=max(145, event.width-76)), add="+")

        self.results_table = ResultsTable(center, self)
        self.results_table.grid(row=2, column=0, sticky="nsew")

        self.compare_bar = ttk.Frame(center, style="Card.TFrame", padding=(12, 8))
        self.compare_label = ttk.Label(self.compare_bar, text="", background=SURFACE, foreground=TEXT, font=("Segoe UI", 9, "bold"))
        self.compare_label.pack(side="left")
        ttk.Button(self.compare_bar, text="Clear", command=self.clear_compare).pack(side="right")
        ttk.Button(self.compare_bar, text="Compare", style="Primary.TButton", command=self.show_compare).pack(side="right", padx=(0, 8))

        # Right: one selected-car panel. This replaces duplicated preview/action areas.
        # Fixed shell: content can grow vertically but cannot resize the table/window.
        self.preview_host = ScrollFrame(outer, surface=True, border=True, width=320)
        self.preview_host.grid(row=1, column=2, sticky="nsew")
        self.preview_host.pack_propagate(False)
        self.preview_host.grid_propagate(False)
        self.preview_host.canvas.configure(width=300)
        self.selection_panel = SelectionPanel(self.preview_host.inner, self)
        self.selection_panel.pack(fill="x", expand=False)

        self._restore_find_state()
        self._install_filter_autosave()
        if self.search_in_progress:
            self.search_button.configure(text="Stop", state="normal")
            self.search_status.configure(text="Searching in the background. Results appear as sources respond.")
            self._update_source_summary(searching=True)
        elif not self.ready_state:
            self.search_status.configure(text=self._last_search_summary or
                                         "Search filters and results are preserved.")
            if self.last_source_statuses:
                self._update_source_summary(statuses=self.last_source_statuses)
        if self._rerank_on_find:
            self._rerank_on_find = False
            self.rerank_results()
        else:
            self.render_results()

    def _clear_search_feedback(self, *_args):
        self.search_feedback.set("")
        self.search_feedback_label.grid_remove()

    def _show_search_feedback(self, text, field=None):
        self.search_feedback.set(text)
        self.search_feedback_label.grid()
        if field is not None:
            field.focus_set()

    def _build_filters(self, parent):
        top = ttk.Frame(parent, style="Top.TFrame")
        top.pack(fill="x", pady=(0, 10))
        ttk.Label(top, text="Filters", background=SURFACE, foreground=TEXT, font=("Segoe UI", 12, "bold")).pack(side="left")
        ttk.Button(top, text="Clear", command=self.reset_filters).pack(side="right")

        def section(title):
            ttk.Label(parent, text=title, background=SURFACE, foreground=TEXT, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(10, 5))

        def label(text, container=None):
            c = container or parent
            ttk.Label(c, text=text, background=SURFACE, foreground=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(3, 2))

        def entry_var(default="", container=None):
            c = container or parent
            v = tk.StringVar(value=default)
            ttk.Entry(c, textvariable=v).pack(fill="x")
            return v

        section("Distance")
        label("Search radius (miles)")
        self.radius_var = tk.StringVar(value=str(store.get_setting("search_radius", "50")))
        radius = block_combo_wheel(ttk.Combobox(parent, textvariable=self.radius_var, state="readonly", values=["10", "25", "50", "100", "200", "500", "All"]))
        radius.pack(fill="x")

        section("Vehicle selection")
        label("Brand")
        self.make_var=tk.StringVar(value="Any")
        makes=["Any"]+sorted(set(MODEL_FAMILIES)|{v.make for v in self.live_results+self.imported if v.make and v.make!="Unknown"})
        make_box=block_combo_wheel(ttk.Combobox(parent,textvariable=self.make_var,values=makes,state="readonly"))
        make_box.pack(fill="x")
        label("Model")
        self.model_var=tk.StringVar(value="Any")
        self.model_box=block_combo_wheel(ttk.Combobox(parent,textvariable=self.model_var,values=["Any"],state="readonly"))
        self.model_box.pack(fill="x")
        make_box.bind("<<ComboboxSelected>>",lambda _e:self._refresh_model_choices(reset=True))
        section("Vehicle basics")
        basics = ttk.Frame(parent, style="Top.TFrame"); basics.pack(fill="x")
        basics.columnconfigure(0, weight=1); basics.columnconfigure(1, weight=1)
        yearbox = ttk.Frame(basics, style="Top.TFrame"); yearbox.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        milebox = ttk.Frame(basics, style="Top.TFrame"); milebox.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        label("Min year", yearbox); self.min_year_var = entry_var("", yearbox)
        label("Max miles", milebox); self.max_mileage_var = entry_var("", milebox)

        self.more_filters_button = ttk.Button(parent, command=self._toggle_more_filters)
        self.more_filters_button.pack(fill="x", pady=(12, 3))
        self.more_filters = ttk.Frame(parent, style="Top.TFrame")
        parent = self.more_filters
        self.option_vars={}
        for field,title,values in (
            ("vehicle_category","Category",CATEGORY_OPTIONS),
            ("body_style","Body style",BODY_OPTIONS),
            ("fuel_type","Fuel",FUEL_OPTIONS),
            ("drivetrain","Drivetrain",DRIVE_OPTIONS),
            ("transmission","Transmission",TRANSMISSION_OPTIONS)):
            label(title)
            var=tk.StringVar(value="Any"); self.option_vars[field]=var
            block_combo_wheel(ttk.Combobox(parent,textvariable=var,values=values,state="readonly")).pack(fill="x")

        section("Price and fuel economy")
        label("Min price"); self.min_price_var = entry_var("")
        label("Minimum combined MPG"); self.min_mpg_var = entry_var("")

        section("History")
        self.clean_title_var = tk.BooleanVar(value=False)
        self.no_structural_var = tk.BooleanVar(value=False)
        self.allow_fleet_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(parent, text="Clean title only", variable=self.clean_title_var).pack(anchor="w")
        ttk.Checkbutton(parent, text="No structural damage", variable=self.no_structural_var).pack(anchor="w")
        ttk.Checkbutton(parent, text="Allow rental / fleet", variable=self.allow_fleet_var).pack(anchor="w")
        self.verified_history_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(parent, text="Verified history only", variable=self.verified_history_var).pack(anchor="w", pady=(3, 0))
        ttk.Label(parent, text="Verified history excludes unknown required fields.", background=SURFACE, foreground=MUTED, font=("Segoe UI", 8), wraplength=210, justify="left").pack(anchor="w", pady=(1, 4))
        label("Maximum reported accidents")
        self.max_acc_var = tk.StringVar(value="Any")
        block_combo_wheel(ttk.Combobox(parent, textvariable=self.max_acc_var, state="readonly", values=["Any", "0", "1", "2", "3"])).pack(fill="x")
        label("Maximum owners")
        self.max_owners_var = tk.StringVar(value="Any")
        block_combo_wheel(ttk.Combobox(parent, textvariable=self.max_owners_var, state="readonly", values=["Any", "1", "2", "3", "4"])).pack(fill="x")

        advanced = [(v, "Any") for v in self.option_vars.values()] + [
            (self.min_price_var, ""), (self.min_mpg_var, ""), (self.max_acc_var, "Any"),
            (self.max_owners_var, "Any"), (self.clean_title_var, False),
            (self.no_structural_var, False), (self.allow_fleet_var, True),
            (self.verified_history_var, False),
        ]
        self._advanced_filter_values = advanced
        for var, _default in advanced:
            var.trace_add("write", self._update_more_filters)
        self._update_more_filters()

    def _toggle_more_filters(self):
        self._more_filters_open = not self._more_filters_open
        self._update_more_filters()

    def _update_more_filters(self, *_args):
        count = sum((v.get().strip() if isinstance(v.get(), str) else v.get()) != default
                    for v, default in self._advanced_filter_values)
        label = "Fewer filters" if self._more_filters_open else "More filters"
        self.more_filters_button.configure(text=f"{label} ({count} active)" if count else label)
        if self._more_filters_open:
            if not self.more_filters.winfo_manager():
                self.more_filters.pack(fill="x", pady=(0, 7))
        elif self.more_filters.winfo_manager():
            self.more_filters.pack_forget()

    def _refresh_model_choices(self,reset=False):
        make=self.make_var.get()
        models=set(known_models(make)) if make!="Any" else set()
        models.update(normalize_model_trim(v.make,v.model,v.trim)[1] for v in self.live_results+self.imported if canonical_make(v.make)==make and v.model and v.model!="Unknown")
        values=["Any"]+sorted(models)
        self.model_box.configure(values=values)
        if reset or self.model_var.get() not in values: self.model_var.set("Any")

    def _int_or_none(self, text: str) -> Optional[int]:
        text = text.strip().replace(",", "").replace("$", "")
        if not text:
            return None
        try:
            if not text.isdecimal(): raise ValueError("Enter a nonnegative whole number")
            return int(text)
        except ValueError:
            raise ValueError("Invalid numeric filter")

    def _filters(self) -> SearchFilters:
        brand_prefs = self.brand_prefs if self.use_brand_prefs else {k: "neutral" for k in self.brand_prefs}
        rank_map = {
            "Best for you": "best_for_you", "Best overall": "best_overall", "Best value": "best_value",
            "Most reliable": "most_reliable", "Lowest cost": "lowest_cost", "Best MPG": "best_mpg"
        }
        result = SearchFilters(
            query=self.query_var.get().strip(),
            makes=[] if self.make_var.get()=="Any" else [self.make_var.get()],
            models=[] if self.model_var.get()=="Any" else [self.model_var.get()],
            **{k:var.get() for k,var in self.option_vars.items()},
            location=self.location_var.get().strip(),
            radius_miles=None if self.radius_var.get() == "All" else int(self.radius_var.get()),
            min_price=self._int_or_none(self.min_price_var.get()),
            max_price=self._int_or_none(self.max_price_var.get()),
            min_year=self._int_or_none(self.min_year_var.get()),
            max_mileage=self._int_or_none(self.max_mileage_var.get()),
            max_owners=None if self.max_owners_var.get() == "Any" else int(self.max_owners_var.get()),
            max_accidents=None if self.max_acc_var.get() == "Any" else int(self.max_acc_var.get()),
            clean_title_only=self.clean_title_var.get(),
            no_structural_damage=self.no_structural_var.get(),
            rental_fleet_allowed=self.allow_fleet_var.get(),
            verified_history_only=self.verified_history_var.get(),
            min_mpg=float(self.min_mpg_var.get()) if self.min_mpg_var.get().strip() else None,
            rank_by=rank_map[self.rank_var.get()],
            brand_preferences=brand_prefs,
        )

        import math
        if result.min_price is not None and result.max_price is not None and result.min_price > result.max_price:
            raise ValueError("Minimum price exceeds maximum price")
        if result.min_year is not None and not 1886 <= result.min_year <= CURRENT_YEAR+1:
            raise ValueError("Invalid model year")
        if result.min_mpg is not None and (not math.isfinite(result.min_mpg) or result.min_mpg < 0):
            raise ValueError("Invalid MPG")
        return result

    def reset_filters(self):
        defaults = self._default_find_state()
        defaults.update(location=self.location_var.get(), radius=self.radius_var.get())
        self.find_state = defaults.copy()
        self._persist_find_state()
        self._restore_find_state()
        self.ready_state = True
        self._show_cached_preview()

    def _score_and_sort(self, vehicles, f, *, limit: int | None = ACTIVE_RESULT_LIMIT):
        q = f.query.lower().strip()
        if q:
            vehicles = [v for v in vehicles if q in f"{v.year} {v.make} {v.model} {v.trim} {v.engine}".lower()]

        # Dedupe after all sources/imports are merged. VIN wins; source URL is fallback.
        dedup = {}
        for v in vehicles:
            key = (v.vin or "").strip().upper() or (v.source_url or "").split("#")[0] or v.id
            old = dedup.get(key)
            if old is None:
                dedup[key] = v
                continue
            dedup[key] = merge(old, v)

        market_estimates(list(dedup.values()))
        scored = []
        refs = {}
        for v in dedup.values():
            key = reference_key(v)
            if key not in refs:
                refs[key] = self.price_engine.catalog.get(v)
            apply_reference(v, refs[key] or {})
            discontinued, _ = is_known_discontinued(v.make, v.model, CURRENT_YEAR)
            if discontinued:
                v.latest_model_match = "discontinued"
                v.latest_new_price = None
                v.comparable_new_price = None
            b = score(v, f)
            if not b.excluded:
                scored.append((v, b))

        recommendation_priority = {
            "STRONG BUY": 9, "BUY": 8, "NEGOTIATE": 7, "INSPECT FIRST": 6,
            "CONSIDER WITH CAUTION": 5, "VERIFY HISTORY": 4, "VALUE CHECK": 3,
            "INSUFFICIENT DATA": 2, "BUY NEW INSTEAD": 1, "POOR VALUE": 1,
            "AVOID": 0, "HISTORY CONFLICT": 0, "VERIFY LISTING": 2, "VERIFY LOCATION": 2, "EXCLUDED": -1,
        }

        def value_evidence(v):
            # A current/new-equivalent comparison is the strongest evidence. Original MSRP
            # alone is useful, but it cannot prove the used car beats buying new today.
            reference,confidence=comparable_reference(v)
            if reference and confidence=="verified": return 3
            if reference or (v.local_market_value and v.market_sample_count>=3): return 2
            if v.original_msrp and v.original_msrp_confidence=="verified": return 1
            return 0

        def sort_key(item):
            v, b = item
            evidence = value_evidence(v)
            rec = recommendation_priority.get(b.recommendation, 0)
            if f.rank_by == "best_overall": return (evidence, rec, b.purchase_score)
            if f.rank_by == "best_value": return (evidence, rec, b.categories.get("Value", 0), b.purchase_score)
            if f.rank_by == "most_reliable": return (evidence, rec, b.categories.get("Reliability", 0))
            if f.rank_by == "lowest_cost": return (evidence, rec, b.categories.get("Ownership cost", 0))
            if f.rank_by == "best_mpg": return (evidence, rec, v.mpg_combined or 0)
            return (evidence, rec, b.personal_match_score)
        scored.sort(key=sort_key, reverse=True)

        # Broad searches should offer choices rather than 30 nearly identical Camrys or
        # Corollas at the top. Interleave model families for the first screen only; every
        # matching vehicle remains in the result set. A specific text query keeps the
        # normal strict ranking order.
        if not q and f.rank_by in {"best_for_you", "best_overall", "best_value"} and len(scored) > 12:
            head_target = min(48, len(scored))
            groups = {}
            group_order = []
            for item in scored:
                v, _b = item
                # Interleave makes first. This prevents a reliability-heavy broad search
                # from filling the entire first screen with Toyota-family results while
                # still preserving every Toyota in the full result set.
                g = v.make.strip().lower() or "unknown"
                g = ((value_evidence(v), recommendation_priority.get(_b.recommendation, 0)), g)
                if g not in groups:
                    groups[g] = []; group_order.append(g)
                groups[g].append(item)
            diversified=[]
            while len(diversified) < head_target:
                progressed=False
                tier = max((g[0] for g in group_order if groups[g]), default=(-1,-1))
                for g in group_order:
                    if g[0] == tier and groups[g] and len(diversified) < head_target:
                        diversified.append(groups[g].pop(0)); progressed=True
                if not progressed:
                    break
            used_ids={id(x) for x in diversified}
            remainder=[x for x in scored if id(x) not in used_ids]
            scored=diversified+remainder
        if limit is None:
            return scored
        return scored[:max(0, int(limit))]

    def _trim_live_pool(self, f: SearchFilters):
        """Bound the in-memory candidate pool without turning it into a lifetime cap."""
        if len(self.live_results) <= CANDIDATE_POOL_LIMIT:
            return
        ranked = self._score_and_sort(self.live_results, f, limit=CANDIDATE_POOL_LIMIT)
        self.live_results = [v for v, _b in ranked]

    @staticmethod
    def _search_signature(f: SearchFilters) -> str:
        # Ranking/brand preferences do not change which source pages should rotate.
        data = f.model_dump(exclude={"rank_by", "brand_preferences"})
        return json.dumps(data, sort_keys=True, separators=(",", ":"))

    def rerank_results(self):
        if self.active_page != "find":
            self._rerank_on_find = True
            return
        if not self.live_results and not self.imported:
            self.current_results=[]
            self._current_result_keys=set()
            self.render_results()
            return
        try:
            f = self._filters()
        except ValueError:
            return
        self.current_results = self._score_and_sort(self.live_results + self.imported, f)
        self._current_result_keys = {self._vehicle_key(v) for v, _b in self.current_results}
        self.render_results()

    def _cache_for_filters(self, f: SearchFilters) -> list[VehicleListing]:
        cached: list[VehicleListing] = []
        for raw in store.list_cached_inventory(limit=CACHE_SCAN_LIMIT):
            try:
                v = VehicleListing(**raw)
                same_area = (v.search_location or "").strip().lower() == f.location.strip().lower()
                same_radius = v.search_radius_miles == f.radius_miles
                if v.source_url and same_area and same_radius and fresh(v):
                    v = v.model_copy(deep=True)
                    v.availability_status = "Cached listing — refreshing"
                    cached.append(v)
            except Exception:
                continue
        return cached

    def _source_names(self) -> list[str]:
        names = []
        for provider in getattr(self.provider, "providers", []):
            name = getattr(provider, "name", provider.__class__.__name__)
            if name not in names:
                names.append(name)
        return names or ["TrueCar", "Cars.com", "Autotrader", "Local dealers"]

    def _update_source_summary(self, statuses: list[dict] | None = None, searching: bool = False):
        if not hasattr(self, "source_summary_var"):
            return
        parts: list[str] = []
        if statuses is not None:
            by_name = {str(st.get("name", "Source")): st for st in statuses}
            for name in self._source_names():
                st = by_name.get(name)
                if st is None:
                    parts.append(f"{name}: no status")
                    continue
                count = int(st.get("count", 0) or 0)
                if not st.get("ok"):
                    parts.append(f"{name}: unavailable")
                elif str(st.get("mode", "")) == "cancelled":
                    parts.append(f"{name}: stopped")
                else:
                    parts.append(f"{name}: {count}")
        elif searching:
            for name in self._source_names():
                count = int(self.source_progress.get(name, 0))
                parts.append(f"{name}: {count}" if count else f"{name}: searching")
        else:
            parts = self._source_names()
        self.source_summary_var.set("  •  ".join(parts))

    def _show_cached_preview(self):
        # Compatibility helper. Opening or navigating the app never scans/scores a
        # potentially huge disk cache automatically.
        self.ready_state = True
        self.search_status.configure(text="Set your location and select Search cars.")
        self.render_results()

    @staticmethod
    def _vehicle_key(v: VehicleListing) -> str:
        return (v.vin or "").strip().upper() or (v.source_url or "").split("#")[0] or v.id

    def _schedule_score_refresh(self, delay_ms: int = 600):
        # Throttle rather than re-score/re-sort the entire market for every returned page.
        if self._pending_score_id is None and not self._closing:
            self._pending_score_id = self.after(delay_ms, self._refresh_live_results)

    def _refresh_live_results(self):
        self._pending_score_id = None
        if self._closing:
            return
        try:
            f = self.last_search_filters or self._filters()
        except Exception:
            return
        self._trim_live_pool(f)
        self.current_results = self._score_and_sort(self.live_results + self.imported, f)
        self._current_result_keys = {self._vehicle_key(v) for v, _b in self.current_results}
        if self.active_page == "find": self.render_results()

    def stop_search(self):
        if not self.search_in_progress:
            return
        self.search_cancel.set()
        self._auto_price_budget = 0
        self.search_in_progress = False
        if hasattr(self, "search_button"):
            self.search_button.configure(text="Search cars", state="normal")
        if hasattr(self, "search_status"):
            self.search_status.configure(text=f"Stopping search • {len(self.live_results)} listings found so far")

    def run_search(self):
        if self.search_in_progress:
            self.stop_search()
            return
        try:
            f = self._filters()
        except ValueError as exc:
            reason = str(exc)
            if reason not in {"Minimum price exceeds maximum price", "Invalid model year", "Invalid MPG"}:
                reason = "Check your numeric filters. Use whole numbers for prices, mileage and year."
            self._show_search_feedback(reason)
            return
        if not f.location:
            self._show_search_feedback("Enter a city and state to search nearby listings.", self.location_entry)
            return

        self._clear_search_feedback()
        self._capture_find_state()
        self._persist_find_state()
        self.last_search_filters = f
        self._auto_price_budget = 6
        self._start_catalog_sync()
        self._clear_pending_price_reference_jobs()
        # A previous network outage must not make MSRP/New Equivalent permanently
        # unavailable for the rest of the app session. Retry negative references on a
        # deliberate new Search; positive/cached references remain cheap and reusable.
        self._price_ref_state = {k: state for k, state in self._price_ref_state.items() if state != "unavailable"}
        self._price_browser_attempted.clear()
        signature = self._search_signature(f)
        refresh_cycle = self._search_cycles.get(signature, 0)
        self._search_cycles[signature] = refresh_cycle + 1
        # A fresh provider instance isolates a new refresh from any cancelled source
        # thread that is still unwinding in the background.
        search_provider = LiveInventoryProvider(refresh_cycle=refresh_cycle)
        self.provider = search_provider
        if self._pending_score_id is not None:
            self.after_cancel(self._pending_score_id); self._pending_score_id = None
        self.search_token += 1
        token = self.search_token
        self.search_cancel = threading.Event()
        cancel_event = self.search_cancel
        self.search_in_progress = True
        self.ready_state = False
        self.last_source_statuses = []
        self.source_progress = {name: 0 for name in self._source_names()}
        self._last_refresh_new_count = 0
        self._update_source_summary(searching=True)
        self._last_progress_ui = 0.0
        self.search_button.configure(state="normal", text="Stop")

        # Cache is used only after an explicit Search click. Startup/navigation stays instant.
        cached = self._cache_for_filters(f)
        self.live_results = cached
        self._trim_live_pool(f)
        self.current_results = self._score_and_sort(self.live_results + self.imported, f) if self.live_results or self.imported else []
        self._current_result_keys = {self._vehicle_key(v) for v, _b in self.current_results}
        if cached:
            self.search_status.configure(text=f"Showing {len(self.current_results)} cached matches while we check for fresh listings.")
        else:
            self.search_status.configure(text="Searching live inventory…")
        self.render_results()

        def on_batch(batch, source_name):
            if not cancel_event.is_set() and not self._closing:
                self._ui_events.put(("search_batch", token, f, list(batch), str(source_name)))

        def worker():
            try:
                live = search_provider.search(f, on_batch=on_batch, cancel_event=cancel_event)
                errors = list(getattr(search_provider, "last_errors", []))
                statuses = list(getattr(search_provider, "last_statuses", []))
            except Exception as exc:
                live = []
                errors = [str(exc)]
                statuses = []
            if not self._closing:
                self._ui_events.put(("search_done", token, f, live, errors, statuses, cancel_event.is_set()))
        threading.Thread(target=worker, daemon=True, name="CarScoutSearch").start()

    def _accept_live_batch(self, token, f, batch, source_name):
        if token != self.search_token or not self.search_in_progress or self._closing:
            return
        by_key = {self._vehicle_key(v): v for v in self.live_results}
        new_count = 0
        for v in batch:
            v.search_location = f.location
            v.search_radius_miles = f.radius_miles
            key = self._vehicle_key(v)
            if key not in by_key:
                new_count += 1
            else:
                v = merge(by_key[key], v)
            by_key[key] = v
        self._last_refresh_new_count += new_count
        self.live_results = list(by_key.values())
        if len(self.live_results) > CANDIDATE_POOL_LIMIT*2:
            self._trim_live_pool(f)
        self._schedule_score_refresh()

        self.source_progress[source_name] = self.source_progress.get(source_name, 0) + new_count
        now = time.monotonic()
        if self.active_page == "find" and now - self._last_progress_ui >= 0.35:
            self._last_progress_ui = now
            self.search_status.configure(text=f"Searching • {self._last_refresh_new_count} new listings found")
            self._update_source_summary(searching=True)

    def _finish_live_search(self, token, f, live, errors, statuses, cancelled=False):
        if token != self.search_token or self._closing:
            return
        self.search_in_progress = False
        self.last_source_statuses = statuses
        if self.active_page == "find":
            self._update_source_summary(statuses=statuses)
            self.search_button.configure(state="normal", text="Search cars")

        if live:
            by_key = {self._vehicle_key(v): v for v in self.live_results}
            for v in live:
                v.search_location = f.location
                v.search_radius_miles = f.radius_miles
                key = self._vehicle_key(v)
                if key in by_key:
                    v = merge(by_key[key], v)
                by_key[key] = v
            self.live_results = list(by_key.values())
            self._trim_live_pool(f)
            self._cache_results_async()
        elif not self.live_results:
            self.live_results = self._cache_for_filters(f)
            self._trim_live_pool(f)

        self.current_results = self._score_and_sort(self.live_results + self.imported, f)
        self._current_result_keys = {self._vehicle_key(v) for v, _b in self.current_results}
        # "Local dealers" can be reachable with zero listings while every car marketplace
        # is blocked; that must read as unavailable sources, not as filters hiding cars.
        primary = [x for x in statuses if x.get("name") in {"TrueCar", "Cars.com", "Autotrader"}] or statuses
        self._last_search_failed = bool(errors) and not any(x.get("ok") for x in primary)
        if cancelled:
            status = f"Search stopped. Kept {len(self.current_results)} matching cars."
        elif self.current_results:
            status = f"{len(self.current_results)} matching cars."
            if errors:
                status += f" {len(errors)} source(s) unavailable."
        elif self._last_search_failed:
            status = "Could not reach the listing sources. Open Source status for details."
        else:
            status = "No cars match your search. Try a wider radius or fewer filters."
        self._last_search_summary = status
        if self.active_page == "find":
            self.search_status.configure(text=status)
            self.render_results()

    def render_results(self):
        if not hasattr(self, "results_table"):
            return
        count = len(self.current_results)
        if count:
            label = (f"Best {ACTIVE_RESULT_LIMIT} cars" if count >= ACTIVE_RESULT_LIMIT else f"{count} matching cars")
        else:
            label = "Ready" if self.ready_state else "0 matching cars"
        self.result_count.configure(text=label)
        self.rank_picker.configure(state="readonly" if count else "disabled")
        if count:
            hint = "Select a car for details. - = unavailable; From = base price; ~ = estimate."
            self.results_table.set_hint(hint)
            self.results_table.set_rows(list(self.current_results), preferred_key=self.selected_result_key)
            self._schedule_price_references(searching=self.search_in_progress)
        else:
            self.results_table.clear()
            if self.search_in_progress:
                hint = "Searching nearby listings…"
            elif self.ready_state:
                hint = "New search\nEnter a city and state, then select Search cars."
            elif self._last_search_failed:
                hint = "Sources unavailable\nCheck Source status or try again."
            else:
                hint = "No matching cars\nTry a wider radius or fewer filters."
            self.results_table.set_hint(hint, empty=True)
        self._update_compare_bar()

    def show_source_status(self):
        statuses = self.last_source_statuses
        if not statuses:
            messagebox.showinfo("Source status", "Run a search first. CarScout will show each inventory source and whether it returned listings.")
            return
        w = tk.Toplevel(self); w.title("Inventory source status"); w.geometry("700x620"); w.minsize(600, 420); w.transient(self); w.configure(bg=BG)
        scroll = ScrollFrame(w)
        scroll.pack(fill="both", expand=True)
        outer = ttk.Frame(scroll.inner, style="Bg.TFrame", padding=18); outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Inventory source status", style="Section.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Sources are independent. One blocked marketplace should not stop the others.", style="Sub.TLabel").pack(anchor="w", pady=(3, 12))
        for st in sorted(statuses, key=lambda x: x.get("name", "")):
            card = ttk.Frame(outer, style="Card.TFrame", padding=12); card.pack(fill="x", pady=(0, 8))
            ok = bool(st.get("ok")); count = int(st.get("count", 0) or 0)
            head = ttk.Frame(card, style="Card.TFrame"); head.pack(fill="x")
            ttk.Label(head, text=str(st.get("name", "Source")), background=SURFACE, foreground=TEXT, font=("Segoe UI", 10, "bold")).pack(side="left")
            ttk.Label(head, text=(f"Reachable • {count} listing{'s' if count != 1 else ''}" if ok else "Unavailable"), background=SURFACE, foreground=(GOOD if ok else DANGER)).pack(side="right")
            if st.get("mode"):
                mode_text = str(st.get("mode")).replace("requests", "Direct").replace("browser", "Browser-assisted")
                ttk.Label(card, text=f"Access: {mode_text}", background=SURFACE, foreground=MUTED).pack(anchor="w", pady=(4, 0))
            if st.get("error"):
                ttk.Label(card, text=str(st.get("error")), background=SURFACE, foreground=MUTED, wraplength=610).pack(anchor="w", pady=(5, 0))
            if st.get("search_url"):
                ttk.Button(card, text="Open this source search ↗", command=lambda u=st.get("search_url"): webbrowser.open(u)).pack(anchor="w", pady=(7, 0))

    def open_source_searches(self):
        try:
            f = self.last_search_filters or self._filters()
            urls = self.provider.source_search_urls(f)
        except Exception as exc:
            messagebox.showerror("Source searches", str(exc))
            return
        if not urls:
            messagebox.showinfo("Source searches", "No direct source-search links are available for this search.")
            return
        w = tk.Toplevel(self); w.title("Open source searches"); w.geometry("520x260"); w.transient(self); w.configure(bg=BG)
        outer = ttk.Frame(w, style="Bg.TFrame", padding=18); outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Open the same search at a source", style="Section.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Use this when a marketplace blocks automated inventory access. It does not change your CarScout filters.", style="Sub.TLabel", wraplength=470).pack(anchor="w", pady=(3, 12))
        for name, url in urls:
            ttk.Button(outer, text=f"{name} ↗", command=lambda u=url: webbrowser.open(u)).pack(fill="x", pady=(0, 7))

    def _start_browser_bridge(self, key):
        from app.browser_bridge import BrowserBridge
        if self._browser_bridge:
            return True
        self._browser_generation += 1
        generation = self._browser_generation

        def deliver(url, text=""):
            event = (generation, url, text)
            try:
                self._browser_events.put_nowait(event)
            except queue.Full:
                try:
                    self._browser_events.get_nowait()
                except queue.Empty:
                    pass
                self._browser_events.put_nowait(event)

        try:
            self._browser_bridge = BrowserBridge(key, deliver)
        except ValueError:
            # A malformed saved key can never pair; clear it so a new code can be made.
            self._browser_pairing_key = ""
            store.set_setting("marketplace_browser_pairing", "")
            self._browser_status.set("Saved pairing code was invalid. Select Enable and copy pairing code to make a new one.")
            return False
        except (OSError, TypeError):
            self._browser_status.set("Couldn’t start auto-detect. Close any extra CarScout windows and retry.")
            return False
        self._browser_status.set("Ready on this computer. Connect the browser extension once.")
        return True

    def _review_browser_listing(self):
        url = self._browser_listing_url
        if not url:
            return
        existing = getattr(self, "_marketplace_panel", None)
        if existing is not None and existing.winfo_exists():
            fields = existing._marketplace_fields
            has_draft = any(field.get().strip() for k, field in fields.items() if k != "url")
            has_draft = has_draft or bool(existing._marketplace_description.get("1.0", "end-1c").strip())
            if has_draft and fields["url"].get() != url and not messagebox.askyesno(
                    "Review another listing?", "Replace the current import form with the newly detected link?",
                    parent=existing.winfo_toplevel()):
                return
        self.open_marketplace(("item", url), self._browser_listing_details())
        self._dismiss_browser_listing()

    def _browser_listing_details(self):
        if not self._browser_listing_text:
            return {}
        try:
            from app.marketplace_paste import extract
            return extract(self._browser_listing_text)
        except (ValueError, OverflowError):
            return {}

    def _dismiss_browser_listing(self):
        self._browser_listing_url = None
        self._browser_listing_text = ""
        self.nav_browser_notice.pack_forget()

    def _save_browser_connector(self, parent):
        path = filedialog.asksaveasfilename(parent=parent, title="Save CarScout Browser Connector",
                                            defaultextension=".zip", initialfile="CarScout-Browser-Connector.zip",
                                            filetypes=[("ZIP archive", "*.zip")])
        if not path:
            return
        try:
            save_connector_zip(Path(path))
        except OSError as exc:
            messagebox.showerror("Browser Connector", f"Could not save the connector: {exc}", parent=parent)
            return
        self._browser_status.set("Connector saved. Extract the ZIP, then load its folder in your browser's Extensions page.")

    def _browser_setup(self):
        import secrets
        window = tk.Toplevel(self)
        window.title("Marketplace auto-detect")
        window.geometry("620x470")
        window.minsize(560, 400)
        window.transient(self)
        window.configure(bg=BG)
        card = ttk.Frame(window, style="Card.TFrame", padding=16)
        card.pack(fill="both", expand=True, padx=12, pady=12)
        ttk.Label(card, text="Marketplace auto-detect", style="Section.TLabel").pack(anchor="w")

        status_frame = ttk.Frame(card, style="Card.TFrame")
        status_frame.pack(fill="x", pady=(8, 10))
        ttk.Label(status_frame, text="Status", style="Sub.TLabel").pack(anchor="w")
        ttk.Label(status_frame, textvariable=self._browser_status, style="Sub.TLabel",
                  wraplength=560, justify="left").pack(anchor="w")

        paired_var = tk.StringVar(value="Yes" if self._browser_pairing_key else "No")
        running_var = tk.StringVar(value="Yes" if self._browser_bridge is not None else "No")
        diag = ttk.Frame(card, style="Card.TFrame")
        diag.pack(fill="x", pady=(0, 10))
        ttk.Label(diag, text="Diagnostics", style="Sub.TLabel").pack(anchor="w")
        for label, variable in (
            ("Pairing code saved", paired_var),
            ("Receiver running", running_var),
            ("Last listing received", self._browser_last_received_var),
            ("Last result", self._browser_last_result_var),
        ):
            row = ttk.Frame(diag, style="Card.TFrame")
            row.pack(fill="x", pady=1)
            ttk.Label(row, text=label + ":", style="Sub.TLabel", width=22).pack(side="left")
            ttk.Label(row, textvariable=variable, style="Sub.TLabel", wraplength=360, justify="left").pack(side="left")

        ttk.Label(card, text="1. Save and extract the connector. Open chrome://extensions or edge://extensions, turn on Developer mode, and choose Load unpacked.",
                  style="Sub.TLabel", wraplength=560, justify="left").pack(anchor="w", pady=(4, 4))
        ttk.Button(card, text="Save Browser Connector ZIP…", command=lambda: self._save_browser_connector(window)).pack(
            anchor="w", pady=(2, 8))
        ttk.Label(card, text="2. Enable and copy the code below, then paste it into the extension and select Connect.",
                  style="Sub.TLabel", wraplength=560, justify="left").pack(anchor="w", pady=(0, 4))
        ttk.Label(card, text="Only an individual listing link and its visible details (title, price, mileage, location, description) are sent to this app. No login, cookies or browsing history is read. Nothing is added until you confirm.",
                  style="Sub.TLabel", wraplength=560, justify="left").pack(anchor="w", pady=(0, 8))
        buttons = ttk.Frame(card, style="Card.TFrame")
        buttons.pack(fill="x")

        def enable_or_copy():
            key = self._browser_pairing_key or secrets.token_urlsafe(24)
            if not self._start_browser_bridge(key):
                self._browser_status.set("Could not start the receiver. Close any extra CarScout windows and retry.")
                running_var.set("No")
                return
            self._browser_pairing_key = key
            store.set_setting("marketplace_browser_pairing", key)
            self.clipboard_clear()
            self.clipboard_append(key)
            self._browser_status.set("Pairing code copied. Paste it into the extension and select Connect.")
            off.configure(state="normal")
            paired_var.set("Yes")
            running_var.set("Yes")

        def copy_code():
            if not self._browser_pairing_key:
                self._browser_status.set("No pairing code is saved yet. Select Enable and copy pairing code first.")
                return
            self.clipboard_clear()
            self.clipboard_append(self._browser_pairing_key)
            self._browser_status.set("Pairing code copied. Paste it into the extension and select Connect.")

        def test_connection():
            if self._browser_bridge is None:
                self._browser_status.set("Receiver is not running. Select Enable and copy pairing code, then paste the code into the extension.")
                running_var.set("No")
            else:
                self._browser_status.set("Receiver is running. Open one individual Facebook Marketplace listing in the paired browser to test it.")
                running_var.set("Yes")

        def turn_off():
            self._browser_generation += 1
            if self._browser_bridge:
                self._browser_bridge.close()
                self._browser_bridge = None
            self._browser_pairing_key = ""
            store.set_setting("marketplace_browser_pairing", "")
            self._dismiss_browser_listing()
            self._browser_status.set("Off. Re-enable it to get a new pairing code.")
            off.configure(state="disabled")
            paired_var.set("No")
            running_var.set("No")
            self._browser_last_received_var.set("None yet")
            self._browser_last_result_var.set("No listing received yet.")

        ttk.Button(buttons, text="Enable and copy pairing code", style="Primary.TButton",
                   command=enable_or_copy).pack(side="left")
        off = ttk.Button(buttons, text="Turn off", command=turn_off,
                         state="normal" if self._browser_pairing_key else "disabled")
        off.pack(side="left", padx=8)
        ttk.Button(buttons, text="Copy code", command=copy_code).pack(side="left")
        ttk.Button(buttons, text="Test", command=test_connection).pack(side="left", padx=8)
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")
        ttk.Label(card, text="Troubleshooting: if nothing is received, check that the extension is loaded, the code matches, and CarScout is running. If details are missing, open one individual listing and wait a few seconds. If the receiver will not start, close extra CarScout windows and retry.",
                  style="Sub.TLabel", wraplength=560, justify="left").pack(anchor="w", pady=(10, 0))
        window.bind("<Escape>", lambda _event: window.destroy())
        return

    def open_marketplace(self, routed=None, details=None):
        from app.marketplace_import import mount, configure_route, fill_details
        if self.active_page!="find":
            self.show_find()
        existing = getattr(self, "_marketplace_panel", None)
        if existing is not None and existing.winfo_exists():
            panel = existing
            panel.winfo_toplevel().lift()
        else:
            window = tk.Toplevel(self)
            window.title("Import from Facebook Marketplace")
            window.geometry("710x540")
            window.minsize(570, 470)
            window.transient(self)
            window.configure(bg=BG)
            window.bind("<Escape>", lambda _e: window.destroy())
            toolbar = ttk.Frame(window, style="Card.TFrame", padding=(13, 9))
            toolbar.pack(fill="x")
            ttk.Label(toolbar, text="Paste works without setup.", style="Sub.TLabel").pack(side="left")
            ttk.Button(toolbar, text="Set up browser auto-detect", command=self._browser_setup).pack(side="right")
            content = ScrollFrame(window, surface=True)
            content.pack(fill="both", expand=True)
            content.inner.columnconfigure(0, weight=1)
            panel = mount(content.inner, self, {"SURFACE": SURFACE, "TEXT": TEXT}, on_close=window.destroy)
            self._marketplace_panel = panel
        if routed is not None:
            configure_route(panel,*routed)
            if details is not None:
                fill_details(panel,details)

    def import_url(self):
        from app.marketplace_links import route
        url = simpledialog.askstring("Import a listing", "Paste the link to one vehicle listing:", parent=self)
        if not url or not url.strip():
            return
        url=url.strip()
        routed=route(url)
        if routed is not None:
            self.open_marketplace(routed)
            return
        popup = self._working("Importing listing", "Reading structured vehicle data…")
        def worker():
            try:
                v = import_listing(url)
                self._ui_events.put(("import_done", popup, v))
            except Exception as e:
                self._ui_events.put(("import_failed", popup, "Import failed", str(e)))
        threading.Thread(target=worker, daemon=True).start()

    def _finish_import(self, popup, v):
        popup.destroy()
        self.imported = [x for x in self.imported if x.id != v.id] + [v]
        self.rerank_results()
        if self.active_page == "find":
            shown = self._vehicle_key(v) in self._current_result_keys
            self.search_status.configure(text="Listing added." if shown else
                                         "Listing imported, but your current filters hide it.")

    def _working(self, title, text):
        w = tk.Toplevel(self); w.title(title); w.geometry("360x130"); w.transient(self); w.grab_set(); w.configure(bg=SURFACE)
        ttk.Label(w, text=text, background=SURFACE, foreground=TEXT, font=("Segoe UI", 11, "bold")).pack(pady=(28, 10))
        pb = ttk.Progressbar(w, mode="indeterminate"); pb.pack(fill="x", padx=30); pb.start(12)
        return w

    def _fail_work(self, popup, title, message):
        popup.destroy(); messagebox.showerror(title, message)

    # ---------------- Save / compare ----------------
    def toggle_save(self, v: VehicleListing):
        if v.id in self.saved_ids:
            store.unsave_car(v.id)
            self.saved_ids.discard(v.id)
        else:
            store.save_car(v.model_dump())
            self.saved_ids.add(v.id)
        if self.active_page == "find" and hasattr(self, "results_table"):
            self.results_table.refresh_selected_actions()
        elif self.active_page == "saved":
            self.show_saved()

    def toggle_compare(self, car_id: str):
        if car_id in self.compare_ids:
            self.compare_ids.remove(car_id)
        else:
            if len(self.compare_ids) >= 5:
                messagebox.showinfo("Compare", "Compare supports up to 5 cars at a time.")
                return
            self.compare_ids.add(car_id)
        if self.active_page == "find":
            self._update_compare_bar()
            if hasattr(self, "results_table"):
                self.results_table.refresh_selected_actions()

    def clear_compare(self):
        self.compare_ids.clear()
        if self.active_page == "find":
            self._update_compare_bar()
            if hasattr(self, "results_table"):
                self.results_table.refresh_selected_actions()

    def _update_compare_bar(self):
        if not hasattr(self, "compare_bar"): return
        n = len(self.compare_ids)
        if n:
            self.compare_label.configure(text=f"{n} car{'s' if n != 1 else ''} selected")
            self.compare_bar.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        else:
            self.compare_bar.grid_forget()

    def _all_known(self) -> dict[str, VehicleListing]:
        d = {v.id: v for v in self.live_results}
        d.update({v.id: v for v in self.imported})
        for raw in store.list_saved():
            try:
                v = VehicleListing(**raw); d.setdefault(v.id, v)
            except Exception:
                pass
        return d

    def show_compare(self):
        known=self._all_known()
        cars = [known.get(i) for i in self.compare_ids]
        cars = [x for x in cars if x]
        if len(cars) < 2:
            messagebox.showinfo("Compare", "Select at least two cars to compare.")
            return
        f = self._filters() if self.active_page == "find" else SearchFilters(brand_preferences=self.brand_prefs if self.use_brand_prefs else {})
        for v in cars:
            self.ensure_price_reference(v, priority=1)
        win = tk.Toplevel(self); win.title("Compare cars"); win.geometry("1050x620"); win.transient(self); win.configure(bg=BG)
        ttk.Label(win, text="Compare", style="Title.TLabel").pack(anchor="w", padx=22, pady=(20, 12))
        frame = ttk.Frame(win, style="Bg.TFrame", padding=(22, 0, 22, 22)); frame.pack(fill="both", expand=True)
        cols = ["Metric"] + [f"{v.year} {v.make} {v.model}" for v in cars]
        tree = ttk.Treeview(frame, columns=list(range(len(cols))), show="headings")
        for idx, c in enumerate(cols):
            tree.heading(idx, text=c); tree.column(idx, width=180 if idx else 170, anchor="w")
        rows = []
        bs = [score(v, f) for v in cars]
        rows.append(["Purchase Score"] + [f"{b.purchase_score:.0f} — {b.recommendation}" for b in bs])
        rows.append(["Price"] + [money(v.price) for v in cars])
        rows.append(["Original MSRP"] + [self.price_reference_text(v, "original", compact=False) for v in cars])
        rows.append(["Latest model MSRP"] + [self.price_reference_text(v, "latest", compact=False) for v in cars])
        rows.append(["Best nearby new"] + [self.price_reference_text(v, "comparable", compact=False) for v in cars])
        rows.append(["Mileage"] + [f"{number(v.mileage)} mi" for v in cars])
        rows.append(["Owners"] + [state_text(v.owners) for v in cars])
        rows.append(["Reported accidents"] + [state_text(v.accidents) for v in cars])
        rows.append(["Title"] + [state_text(v.title_status).title() for v in cars])
        rows.append(["Reliability"] + [f"{b.categories.get('Reliability', 0):.0f}/100" for b in bs])
        rows.append(["Ownership cost"] + [f"{b.categories.get('Ownership cost', 0):.0f}/100" for b in bs])
        rows.append(["Combined MPG"] + [state_text(v.mpg_combined) for v in cars])
        rows.append(["Repairs"] + [f"{money(b.repair_low)}–{money(b.repair_high)}" if b.repair_high else "-" for b in bs])
        for r in rows: tree.insert("", "end", values=r)
        tree.pack(fill="both", expand=True)

    # ---------------- Vehicle details ----------------
    def show_price_research_log(self, v: VehicleListing):
        win = tk.Toplevel(self)
        win.title(f"Price Research Log — {v.year} {v.make} {v.model}")
        win.geometry("980x650")
        win.minsize(760, 480)
        win.configure(bg=BG)

        outer = ttk.Frame(win, style="Bg.TFrame", padding=14)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text=f"{v.year} {v.make} {v.model} {v.trim}".strip(),
                  background=BG, foreground=TEXT, font=("Segoe UI", 14, "bold")).pack(anchor="w")
        ttk.Label(outer, text="Shows exactly why Original MSRP / New Equivalent research succeeded or failed.",
                  background=BG, foreground=MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 10))

        text_wrap = ttk.Frame(outer, style="Card.TFrame")
        text_wrap.pack(fill="both", expand=True)
        text = tk.Text(text_wrap, wrap="word", font=("Consolas", 9), bg=SURFACE, fg=TEXT,
                       relief="flat", padx=12, pady=12)
        ybar = ttk.Scrollbar(text_wrap, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=ybar.set)
        text.pack(side="left", fill="both", expand=True)
        ybar.pack(side="right", fill="y")

        def build_text():
            payload = store.get_research_log(catalog_key(v))
            attempt = store.get_research_attempt(catalog_key(v))
            lines = [
                "VEHICLE",
                f"  Year:       {v.year}",
                f"  Make:       {v.make}",
                f"  Model:      {v.model}",
                f"  Trim:       {v.trim or 'Unknown'}",
                f"  VIN:        {v.vin or 'Unknown'}",
                f"  Engine:     {v.engine or 'Unknown'}",
                f"  Drivetrain: {v.drivetrain or 'Unknown'}",
                "",
                f"Current Original MSRP: {self.price_reference_text(v, 'original', compact=False)}",
                f"Current New Equivalent: {self.price_reference_text(v, 'latest', compact=False)}",
                f"Current state: {self.price_reference_state(v)}",
            ]
            if attempt:
                lines += [
                    "", "ATTEMPT STATE",
                    f"  Research runs: {attempt.get('attempts','')}",
                    f"  Last status:   {attempt.get('status','')}",
                    f"  Last update:   {attempt.get('updated_at','')}",
                    f"  Last error:    {attempt.get('last_error') or 'None recorded'}",
                ]
            components = store.list_research_components(catalog_key(v))
            if components:
                lines += ["", "COMPONENT RETRY STATE"]
                for comp in components:
                    lines += [
                        f"  {comp.get('component','').title():10} status={comp.get('status','')}  attempts={comp.get('attempts',0)}",
                        f"             retry after: {comp.get('next_retry_at') or 'not scheduled'}",
                    ]
                    if comp.get('last_error'):
                        lines.append(f"             note: {comp.get('last_error')}")
            catalog_entry = self.price_engine.catalog.get(v)
            if catalog_entry:
                lines += ["", "LOCAL VEHICLE CATALOG"]
                lines.append(f"  Match:              {catalog_entry.get('catalog_match') or catalog_entry.get('catalog_fallback') or 'stored configuration'}")
                lines.append(f"  Original MSRP:      {money(catalog_entry.get('original_msrp')) if catalog_entry.get('original_msrp') else 'Not stored'}")
                lines.append(f"  Original source:    {catalog_entry.get('original_msrp_source') or 'Unknown'}")
                if catalog_entry.get('original_msrp_source_url'):
                    lines.append(f"  Original URL:       {catalog_entry.get('original_msrp_source_url')}")
                latest_value = catalog_entry.get('latest_new_price')
                latest_state = catalog_entry.get('latest_model_match') or 'unknown'
                lines.append(f"  Latest MSRP:        {money(latest_value) if latest_value else latest_state}")
                lines.append(f"  Latest source:      {catalog_entry.get('latest_new_price_source') or 'Unknown'}")
                if catalog_entry.get('latest_new_price_source_url'):
                    lines.append(f"  Latest URL:         {catalog_entry.get('latest_new_price_source_url')}")
                evidence=catalog_entry.get('evidence') or []
                if evidence:
                    lines.append("  Stored evidence:")
                    for ev in evidence[:6]:
                        lines.append(f"    - {ev.get('source_name') or 'source'}: {money(ev.get('value')) if ev.get('value') else '?'}  authority={ev.get('authority','?')}  trim_match={ev.get('trim_match','?')}")
                        if ev.get('source_url'):
                            lines.append(f"      {ev.get('source_url')}")

            lines += ["", "LATEST RESEARCH RUN"]
            if not payload:
                if self.price_reference_state(v) == "resolving":
                    lines.append("  Research is currently running. Click Refresh Log after it completes.")
                else:
                    lines.append("  No diagnostic run has been stored for this configuration yet.")
                    lines.append("  Click 'Retry research' below to create one.")
                return "\n".join(lines)

            lines += [
                f"  Final status:     {payload.get('status','unknown')}",
                f"  Duration:         {payload.get('duration_seconds','?')} sec",
                f"  Browser fallback: {'enabled' if payload.get('browser_fallback') else 'disabled'}",
                f"  Stored at:        {payload.get('stored_at','')}",
                f"  Summary:          {payload.get('summary','')}",
                "", "STEPS",
            ]
            events = payload.get("events") or []
            for i, event in enumerate(events, 1):
                status = str(event.get("status", "info")).upper()
                lines.append(f"[{i:02d}] {status:12} {event.get('stage','')} — {event.get('source','')}")
                detail = event.get("detail") or ""
                if detail:
                    lines.append(f"     {detail}")
                if event.get("query"):
                    lines.append(f"     Query: {event.get('query')}")
                if event.get("url"):
                    lines.append(f"     URL:   {event.get('url')}")
                if event.get("elapsed") is not None:
                    lines.append(f"     Time:  {event.get('elapsed')} sec")
                lines.append("")
            if payload.get("status") == "unavailable":
                lines += [
                    "WHY THE COLUMNS ARE BLANK",
                    "  The research run completed, but no source returned a price that CarScout",
                    "  could match and validate for this vehicle. The step list above shows whether",
                    "  that was caused by blocked HTTP access, a missing trim/model match, an",
                    "  unparseable page, or simply no usable price evidence.",
                ]
            return "\n".join(lines)

        def refresh():
            body = build_text()
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("1.0", body)
            text.configure(state="disabled")
            return body

        def copy_log():
            body = text.get("1.0", "end-1c")
            try:
                self.clipboard_clear(); self.clipboard_append(body); self.update_idletasks()
            except Exception:
                pass

        def retry():
            self.force_price_reference(v)
            refresh()

        buttons = ttk.Frame(outer, style="Bg.TFrame")
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Refresh log", command=refresh).pack(side="left")
        ttk.Button(buttons, text="Retry research", command=retry).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Copy log", command=copy_log).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right")
        refresh()

    def show_vehicle(self, v: VehicleListing):
        self.ensure_price_reference(v, priority=0)
        f = self._filters() if self.active_page == "find" else SearchFilters(brand_preferences=self.brand_prefs if self.use_brand_prefs else {})
        b = score(v, f)
        win = tk.Toplevel(self); win.title(f"{v.year} {v.make} {v.model}"); win.geometry("950x720"); win.minsize(820, 600); win.transient(self); win.configure(bg=BG)
        head = ttk.Frame(win, style="Top.TFrame", padding=20); head.pack(fill="x")
        photo = AsyncPhoto(head, width=220, height=128); photo.pack(side="left", padx=(0, 16))
        photo.load(v.image_url)
        left = ttk.Frame(head, style="Top.TFrame"); left.pack(side="left", fill="x", expand=True)
        ttk.Label(left, text=f"{v.year} {v.make} {v.model} {v.trim}".strip(), background=SURFACE, foreground=TEXT, font=("Segoe UI", 19, "bold")).pack(anchor="w")
        ttk.Label(left, text=f"{money(v.price)}  •  {number(v.mileage)} miles  •  {v.city}, {v.state}".strip(" ,"), background=SURFACE, foreground=MUTED).pack(anchor="w", pady=(5, 0))
        ttk.Label(left, text=f"Sources: {listing_source_text(v)}", background=SURFACE, foreground=MUTED).pack(anchor="w", pady=(4, 0))
        right = ttk.Frame(head, style="Top.TFrame"); right.pack(side="right")
        ttk.Label(right, text=f"{b.purchase_score:.0f}/100", background=SURFACE, foreground=rec_color(b.recommendation), font=("Segoe UI", 21, "bold")).pack(anchor="e")
        ttk.Label(right, text=b.recommendation, background=SURFACE, foreground=rec_color(b.recommendation), font=("Segoe UI", 9, "bold")).pack(anchor="e")
        ttk.Label(right, text=f"Confidence {b.confidence_score:.0f}%", background=SURFACE, foreground=MUTED).pack(anchor="e")

        tabs = ttk.Notebook(win); tabs.pack(fill="both", expand=True, padx=18, pady=18)
        overview = ttk.Frame(tabs, style="Bg.TFrame", padding=18)
        history = ttk.Frame(tabs, style="Bg.TFrame", padding=18)
        costs = ttk.Frame(tabs, style="Bg.TFrame", padding=18)
        specs = ttk.Frame(tabs, style="Bg.TFrame", padding=18)
        tabs.add(overview, text="Overview"); tabs.add(history, text="History & Condition"); tabs.add(costs, text="Ownership Costs"); tabs.add(specs, text="Specs")
        self._overview_tab(overview, v, b)
        self._history_tab(history, v, b)
        self._costs_tab(costs, v, b)
        self._specs_tab(specs, v, b)

    def _section_box(self, parent, title):
        box = ttk.Frame(parent, style="Card.TFrame", padding=16); box.pack(fill="x", pady=(0, 12))
        ttk.Label(box, text=title, background=SURFACE, foreground=TEXT, font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 8))
        return box

    def _overview_tab(self, parent, v, b):
        box = self._section_box(parent, "Why this ranks here")
        if b.positives:
            for x in b.positives: ttk.Label(box, text=f"✓  {x}", background=SURFACE, foreground=GOOD).pack(anchor="w", pady=2)
        if b.cautions:
            for x in b.cautions: ttk.Label(box, text=f"!  {x}", background=SURFACE, foreground=WARN, wraplength=740).pack(anchor="w", pady=2)
        if not b.positives and not b.cautions:
            ttk.Label(box, text="No strong positives or cautions were available from current data.", background=SURFACE, foreground=MUTED).pack(anchor="w")

        box = self._section_box(parent, "Core scores")
        for key, val in b.categories.items():
            row = ttk.Frame(box, style="Card.TFrame"); row.pack(fill="x", pady=3)
            ttk.Label(row, text=key, background=SURFACE, foreground=TEXT, width=18).pack(side="left")
            pb = ttk.Progressbar(row, maximum=100, value=val); pb.pack(side="left", fill="x", expand=True, padx=10)
            ttk.Label(row, text=f"{val:.0f}", background=SURFACE, foreground=TEXT, width=4).pack(side="right")

        box = self._section_box(parent, "Listing")
        values = [
            ("Dealer", state_text(v.dealer)), ("Sources", listing_source_text(v)),
            ("Availability", state_text(v.availability_status)), ("Last checked", state_text(v.last_checked)),
            ("Listed", f"{v.listed_days} days" if v.listed_days is not None else "-"),
            ("Original MSRP", self.price_reference_text(v, "original", compact=True)),
            ("Latest model MSRP", self.price_reference_text(v, "latest", compact=True)),
            ("Best nearby new", self.price_reference_text(v, "comparable", compact=True)),
            ("Original MSRP source", state_text(v.original_msrp_source)),
            ("Latest MSRP source", state_text(v.latest_new_price_source)),
            ("Nearby new source", state_text(v.comparable_new_source)),
            ("Nearby new dealer", state_text(v.comparable_new_dealer)),
            ("Price drop", money(v.price_drop) if v.price_drop is not None else "-"), ("Estimated local market", money(v.local_market_value)),
        ]
        self._kv(box, values)
        for label, url in (("Original MSRP source", v.original_msrp_source_url), ("New MSRP source", v.latest_new_price_source_url)):
            if url.startswith("https://"):
                ttk.Button(box, text=label + " ↗", command=lambda u=url: webbrowser.open(u)).pack(anchor="w", pady=2)
        links = listing_source_links(v)
        if links:
            link_row = ttk.Frame(box, style="Card.TFrame"); link_row.pack(fill="x", pady=(8, 0))
            for idx, (name, url) in enumerate(links.items()):
                ttk.Button(
                    link_row, text=f"View on {name} ↗",
                    style="Primary.TButton" if idx == 0 else "TButton",
                    command=lambda u=url: webbrowser.open(u),
                ).pack(side="left", padx=(0, 7))
            if v.comparable_new_url:
                ttk.Button(
                    link_row, text="View new alternative ↗",
                    command=lambda u=v.comparable_new_url: webbrowser.open(u),
                ).pack(side="left", padx=(0, 7))

    def _history_tab(self, parent, v, b):
        box = self._section_box(parent, "History")
        self._kv(box, [
            ("Title", state_text(v.title_status).title()), ("Owners", state_text(v.owners)), ("Reported accidents", state_text(v.accidents)),
            ("Accident severity", state_text(v.accident_severity).title()), ("Structural damage", state_text(v.structural_damage)),
            ("Airbag deployment", state_text(v.airbag_deployment)), ("Rental / fleet", state_text(v.rental_or_fleet)),
        ])
        for conflict in v.history_conflicts:
            ttk.Label(box,text=conflict,background=SURFACE,foreground=DANGER,wraplength=720).pack(anchor="w",pady=2)
        box = self._section_box(parent, "Maintenance")
        self._kv(box, [("Service records", state_text(v.service_records)), ("Maintenance gap in available records", state_text(v.maintenance_gap))])
        box = self._section_box(parent, "Condition & Repair Intelligence")
        if not v.repair_issues:
            ttk.Label(box, text="No known repair issue is currently attached to this listing. This does not guarantee defect-free condition.", background=SURFACE, foreground=MUTED, wraplength=760).pack(anchor="w")
        for issue in v.repair_issues:
            total_low = issue.parts_low + issue.labor_low + issue.extras_low
            total_high = issue.parts_high + issue.labor_high + issue.extras_high
            sub = ttk.Frame(box, style="Top.TFrame", padding=12); sub.pack(fill="x", pady=(0, 8))
            ttk.Label(sub, text=f"{issue.name}  •  {issue.status.title()}", background=SURFACE, foreground=TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            self._kv(sub, [("Estimated total", f"{money(total_low)}–{money(total_high)}" if total_high else "-"), ("Difficulty", issue.difficulty), ("Urgency", issue.urgency), ("Safety critical", "Yes" if issue.safety_critical else "No")])
            if issue.notes: ttk.Label(sub, text=issue.notes, background=SURFACE, foreground=MUTED, wraplength=720).pack(anchor="w", pady=(5, 0))
        if b.repair_high:
            ttk.Label(box, text=f"Effective purchase cost after listed repairs: {money(b.effective_cost_low)}–{money(b.effective_cost_high)}", background=SURFACE, foreground=TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(6, 0))

    def _costs_tab(self, parent, v, b):
        box = self._section_box(parent, "Ownership cost snapshot")
        self._kv(box, [
            ("Combined MPG", state_text(v.mpg_combined)), ("Fuel grade", state_text(v.fuel_grade)),
            ("Maintenance cost index", f"{v.maintenance_cost_index:.2f}× baseline" if v.maintenance_cost_index is not None else "-"),
            ("Known/suspected repairs", f"{money(b.repair_low)}–{money(b.repair_high)}" if b.repair_high else "-"),
            ("Comparable used asking price", f"{money(v.local_market_value)} ({v.market_sample_count} peers)" if v.local_market_value else "-"),
            ("Effective purchase cost", f"{money(b.effective_cost_low)}–{money(b.effective_cost_high)}"),
        ])
        note = self._section_box(parent, "Interpretation")
        ttk.Label(note, text="Repair, fuel, maintenance, and depreciation estimates should remain ranges. Missing records are treated as Unknown, not as proof that costs or damage are zero.", background=SURFACE, foreground=MUTED, wraplength=760).pack(anchor="w")

    def _specs_tab(self, parent, v, b):
        box = self._section_box(parent, "Powertrain")
        self._kv(box, [("Engine", state_text(v.engine)), ("Transmission", state_text(v.transmission)), ("Drivetrain", state_text(v.drivetrain)), ("Model reliability", f"{v.reliability:.1f}/10" if v.reliability is not None else "-")])
        box = self._section_box(parent, "Vehicle")
        self._kv(box, [("VIN", state_text(v.vin)), ("Year", v.year), ("Make", v.make), ("Model", v.model), ("Trim", state_text(v.trim)), ("Original MSRP", self.price_reference_text(v, "original", compact=True)), ("Latest model MSRP", self.price_reference_text(v, "latest", compact=True))])

    def _kv(self, parent, pairs):
        for k, val in pairs:
            row = ttk.Frame(parent, style="Top.TFrame"); row.pack(fill="x", pady=2)
            ttk.Label(row, text=str(k), background=SURFACE, foreground=MUTED, width=28).pack(side="left")
            ttk.Label(row, text=state_text(val), background=SURFACE, foreground=TEXT).pack(side="left")

    # ---------------- Saved ----------------
    def show_saved(self):
        self._capture_find_state()
        self._persist_find_state()
        self._clear_body(); self._set_nav("saved")
        outer = ttk.Frame(self.body, style="Bg.TFrame", padding=22); outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Saved", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Saved cars stay on this computer. Select a row for actions.", style="Sub.TLabel").pack(anchor="w", pady=(4, 15))

        raws = store.list_saved()
        self.saved_ids = {str(x.get("id")) for x in raws if isinstance(x, dict) and x.get("id")}
        saved_rows: list[tuple[VehicleListing, object]] = []
        f = SearchFilters(brand_preferences=self.brand_prefs if self.use_brand_prefs else {})
        for raw in raws:
            try:
                v = VehicleListing(**raw)
                self.ensure_price_reference(v)
                saved_rows.append((v, score(v, f)))
            except Exception:
                continue

        if not saved_rows:
            box = ttk.Frame(outer, style="Card.TFrame", padding=24); box.pack(fill="x")
            ttk.Label(box, text="No saved cars yet", background=SURFACE, foreground=TEXT, font=("Segoe UI", 13, "bold")).pack(anchor="w")
            ttk.Label(box, text="Save a car from Find Cars and it will appear here.", background=SURFACE, foreground=MUTED).pack(anchor="w", pady=(5, 0))
            return

        table_card = ttk.Frame(outer, style="Card.TFrame", padding=0)
        table_card.pack(fill="both", expand=True)
        table_card.rowconfigure(0, weight=1)
        table_card.columnconfigure(0, weight=1)

        columns = ("vehicle", "price", "mileage", "score", "dealer", "sources")
        headings = {"vehicle": "Vehicle", "price": "Price", "mileage": "Mileage",
                    "score": "Verdict", "dealer": "Dealer", "sources": "Sources"}
        widths = {"vehicle": 300, "price": 100, "mileage": 110, "score": 170,
                  "dealer": 230, "sources": 160}
        tree = ttk.Treeview(table_card, columns=columns, show="headings", selectmode="browse")
        for col in columns:
            tree.heading(col, text=headings[col], command=lambda c=col: toggle_sort(c))
            tree.column(col, width=widths[col], minwidth=90, anchor="w",
                        stretch=col in {"vehicle", "dealer"})

        ybar = ttk.Scrollbar(table_card, orient="vertical", command=tree.yview)
        xbar = ttk.Scrollbar(table_card, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")

        saved_by_iid: dict[str, tuple[VehicleListing, object]] = {}
        sort_state = {"column": None, "descending": False}

        def iid_for(v: VehicleListing) -> str:
            return "saved-" + hashlib.sha256(str(v.id).encode()).hexdigest()[:24]

        def render(preferred: str | None = None) -> None:
            rows = (sorted_saved_rows(saved_rows, sort_state["column"], sort_state["descending"])
                    if sort_state["column"] else list(saved_rows))
            children = tree.get_children("")
            if children:
                tree.delete(*children)
            saved_by_iid.clear()
            for v, b in rows:
                iid = iid_for(v)
                saved_by_iid[iid] = (v, b)
                tree.insert("", "end", iid=iid, values=(
                    f"{v.year} {v.make} {v.model} {v.trim}".strip(),
                    money(v.price),
                    f"{number(v.mileage)} mi",
                    f"{b.recommendation} {b.purchase_score:.0f}/100",
                    state_text(v.dealer),
                    listing_source_text(v),
                ))
            for col in columns:
                indicator = (" ▼" if sort_state["descending"] else " ▲") if col == sort_state["column"] else ""
                tree.heading(col, text=headings[col] + indicator)
            # Selection is keyed by the vehicle, so it survives sorting and refreshes.
            target = preferred if preferred in saved_by_iid else next(iter(saved_by_iid), None)
            if target:
                tree.selection_set(target)
                tree.focus(target)
                tree.see(target)
            update_actions()

        def toggle_sort(column: str) -> None:
            selected = tree.selection()
            keep = selected[0] if selected else None
            if sort_state["column"] == column:
                sort_state["descending"] = not sort_state["descending"]
            else:
                sort_state["column"] = column
                sort_state["descending"] = column == "score"
            render(keep)

        actions = ttk.Frame(outer, style="Bg.TFrame")
        actions.pack(fill="x", pady=(10, 0))
        selected_label = ttk.Label(actions, text=f"{len(saved_rows)} saved cars", style="Sub.TLabel")
        selected_label.pack(side="left")
        view_btn = ttk.Button(actions, text="View Details", style="Primary.TButton", state="disabled")
        deal_btn = ttk.Button(actions, text="View Deal ↗", state="disabled")
        remove_btn = ttk.Button(actions, text="Remove", state="disabled")
        remove_btn.pack(side="right")
        deal_btn.pack(side="right", padx=(0, 8))
        view_btn.pack(side="right", padx=(0, 8))

        def selected_vehicle():
            sel = tree.selection()
            if not sel:
                return None
            row = saved_by_iid.get(sel[0])
            return row[0] if row else None

        def update_actions(_event=None):
            v = selected_vehicle()
            if v is None:
                view_btn.configure(state="disabled", command=lambda: None)
                deal_btn.configure(state="disabled", command=lambda: None)
                remove_btn.configure(state="disabled", command=lambda: None)
                selected_label.configure(text=f"{len(saved_rows)} saved cars")
                return
            selected_label.configure(text=f"Selected: {v.year} {v.make} {v.model}")
            view_btn.configure(state="normal", command=lambda vv=v: self.show_vehicle(vv))
            remove_btn.configure(state="normal", command=lambda vv=v: self.toggle_save(vv))
            link = v.source_url or next(iter(listing_source_links(v).values()), "")
            deal_btn.configure(
                state="normal" if link else "disabled",
                command=(lambda u=link: webbrowser.open(u)) if link else (lambda: None),
            )

        tree.bind("<<TreeviewSelect>>", update_actions)
        tree.bind("<Double-1>", lambda _e: (self.show_vehicle(selected_vehicle()) if selected_vehicle() else None))
        # Treeview has native wheel scrolling on Windows; keep the scrollbar permanently
        # visible so Saved remains obviously scrollable even with large libraries.
        render()

    def _check_app_update(self, token=None):
        if self._update_busy:
            messagebox.showinfo("CarScout update", "An update check or download is already running.", parent=self)
            return
        if not updater.available():
            messagebox.showinfo("CarScout update", "Updates are available in the packaged Windows EXE. Source builds are updated through Git.", parent=self)
            return
        self._update_busy = True
        self._update_status.set("Checking GitHub for updates…")
        token = os.environ.get("CARSCOUT_GITHUB_TOKEN", "") if token is None else token
        def work():
            try:
                result = updater.check(token)
                event = ("update_checked", result, token, None)
            except updater.AccessRequired:
                event = ("update_checked", None, "", "access")
            except Exception as exc:
                event = ("update_checked", None, "", str(exc)[:300])
            self._ui_events.put(event)
        threading.Thread(target=work, daemon=True, name="CarScoutUpdateCheck").start()

    def _request_update_access(self):
        token = simpledialog.askstring("Private update channel", "GitHub repository read access is required. Enter a fine-grained token with read-only Contents and Actions access to CarScout (not saved), or cancel.", show="*", parent=self)
        if token and token.strip():
            self._check_app_update(token.strip())

    def _download_app_update(self, m, asset, token):
        self._update_busy = True
        self._update_status.set("Downloading and verifying update…")
        def work():
            try:
                stage = updater.download(m, asset, token, self._update_cancel.is_set)
                if self._update_cancel.is_set():
                    import shutil
                    shutil.rmtree(stage, ignore_errors=True)
                    return
                self._ui_events.put(("update_downloaded", stage, m, None))
            except Exception as exc:
                self._ui_events.put(("update_downloaded", None, m, str(exc)[:300]))
        threading.Thread(target=work, daemon=True, name="CarScoutUpdateDownload").start()

    # ---------------- Settings ----------------
    def show_settings(self):
        self._capture_find_state()
        self._persist_find_state()
        self._clear_body(); self._set_nav("settings")

        # Settings can contain dozens of makes. Keep the whole page in one independently
        # scrollable surface so smaller windows never hide brands or the Save button.
        scroll = ScrollFrame(self.body, surface=False, border=False)
        scroll.pack(fill="both", expand=True)
        outer = ttk.Frame(scroll.inner, style="Bg.TFrame", padding=22)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Settings", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            outer,
            text="Personal preferences affect Best for you—not the objective Purchase Score.",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(4, 15))

        appearance=ttk.Frame(outer,style="Card.TFrame",padding=18); appearance.pack(fill="x",pady=(0,12))
        ttk.Label(appearance,text="Appearance",background=SURFACE,foreground=TEXT,font=("Segoe UI",12,"bold")).pack(anchor="w")
        theme_var=tk.StringVar(value=self.theme.title())
        theme_box=block_combo_wheel(ttk.Combobox(appearance,textvariable=theme_var,values=("Light","Dark"),state="readonly",width=12))
        theme_box.pack(anchor="w",pady=(6,0))
        theme_box.bind("<<ComboboxSelected>>",lambda _e:self._change_theme(theme_var.get().lower()))

        bridge_card = ttk.Frame(outer, style="Card.TFrame", padding=18); bridge_card.pack(fill="x", pady=(0, 12))
        ttk.Label(bridge_card, text="Marketplace auto-detect", background=SURFACE, foreground=TEXT,
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Button(bridge_card, text="Browser connector settings", command=self._browser_setup).pack(anchor="w", pady=(6, 0))

        catalog_card = ttk.Frame(outer, style="Card.TFrame", padding=18); catalog_card.pack(fill="x", pady=(0, 12))
        ttk.Label(catalog_card, text="Vehicle pricing catalog", background=SURFACE, foreground=TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(catalog_card, textvariable=self.catalog_status_var, background=SURFACE, foreground=MUTED, wraplength=900).pack(anchor="w", pady=(5, 6))
        ttk.Label(catalog_card, text="CarScout-owned published MSRP snapshots and optional external references. Local SQLite lookup; catalog updates do not require a new EXE.", background=SURFACE, foreground=MUTED, wraplength=900).pack(anchor="w")
        buttons = ttk.Frame(catalog_card, style="Card.TFrame"); buttons.pack(anchor="w", pady=(8, 0))
        ttk.Button(buttons, text="Update pricing catalog", style="Primary.TButton", command=lambda: self._start_catalog_sync(manual=True)).pack(side="left")
        ttk.Button(buttons, text="Import CSV", command=self._import_catalog_csv).pack(side="left", padx=8)
        ttk.Button(buttons, text="Catalog access", command=self._catalog_access).pack(side="left")
        ttk.Button(buttons, text="Update log", command=self._show_catalog_update_log).pack(side="left", padx=8)
        ttk.Label(catalog_card, text="Sources: CarScout published-price catalog · Car Catalog by Jonathan Nadeau (MIT) · optional Trimslate import (CC BY 4.0).", background=SURFACE, foreground=MUTED, wraplength=900).pack(anchor="w", pady=(8, 0))
        ttk.Button(catalog_card, text="Car Catalog source ↗", command=lambda: webbrowser.open("https://github.com/nadeaujonny/car-catalog")).pack(anchor="w", pady=(4,0))

        updates = ttk.Frame(outer, style="Card.TFrame", padding=18); updates.pack(fill="x", pady=(0, 12))
        ttk.Label(updates, text="App updates", background=SURFACE, foreground=TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(updates, text=f"Installed version: {APP_VERSION}. Updates are optional and preserve saved cars and settings.", background=SURFACE, foreground=MUTED, wraplength=900).pack(anchor="w", pady=(4, 8))
        ttk.Button(updates, text="Check for updates", command=self._check_app_update).pack(anchor="w")
        ttk.Label(updates, textvariable=self._update_status, background=SURFACE, foreground=MUTED).pack(anchor="w", pady=(6, 0))

        card = ttk.Frame(outer, style="Card.TFrame", padding=18); card.pack(fill="x")
        ttk.Label(card, text="Brand preference", background=SURFACE, foreground=TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(
            card,
            text="Use this only as a ranking preference. Exact model/year/powertrain/history and deal value still dominate analysis.",
            background=SURFACE, foreground=MUTED, wraplength=900,
        ).pack(anchor="w", pady=(4, 4))
        ttk.Label(card, text="Neutral is the default for every brand.", background=SURFACE, foreground=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 10))
        use_var = tk.BooleanVar(value=self.use_brand_prefs)
        ttk.Checkbutton(card, text="Use my brand preferences", variable=use_var).pack(anchor="w", pady=(0, 10))

        makes = sorted(set(DEFAULT_BRAND_PREFS) | set(self.brand_prefs) | {v.make for v in self.live_results})
        vars_by_make = {}
        table = ttk.Frame(card, style="Card.TFrame"); table.pack(fill="x")
        table.columnconfigure(0, weight=0); table.columnconfigure(1, weight=0)
        for idx, make in enumerate(makes):
            ttk.Label(table, text=make, background=SURFACE, foreground=TEXT, width=22).grid(row=idx, column=0, sticky="w", pady=3)
            sv = tk.StringVar(value=self.brand_prefs.get(make, "neutral")); vars_by_make[make] = sv
            cb = block_combo_wheel(ttk.Combobox(table, textvariable=sv, state="readonly", width=18, values=["preferred", "neutral", "lower", "excluded"]))
            cb.grid(row=idx, column=1, sticky="w", pady=3)

        def save_settings():
            self.use_brand_prefs = use_var.get()
            self.brand_prefs = {m: v.get() for m, v in vars_by_make.items()}
            store.set_setting("use_brand_preferences", self.use_brand_prefs)
            store.set_setting("brand_preferences", self.brand_prefs)
            messagebox.showinfo("Settings", "Preferences saved locally.")
        actions=ttk.Frame(card,style="Card.TFrame"); actions.pack(fill="x",pady=(14,0))
        ttk.Button(actions,text="Save settings",style="Primary.TButton",command=save_settings).pack(side="left")
        def reset_brands():
            for var in vars_by_make.values(): var.set("neutral")
            use_var.set(False)
        ttk.Button(actions,text="Reset to neutral",command=reset_brands).pack(side="left",padx=8)

        about = ttk.Frame(outer, style="Card.TFrame", padding=18); about.pack(fill="x", pady=(14, 20))
        ttk.Label(about, text="Desktop mode", background=SURFACE, foreground=TEXT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        catalog_count = store.vehicle_reference_count()
        ttk.Label(
            about,
            text=(
                "This build runs as a native desktop window. It does not start a localhost web server or open the browser for the main interface.\n\n"
                f"Bundled catalog (Nov 2026): {sum(len(t[4]) for t in TABLES)+len(BASE_ONLY)} published price entries, plus {catalog_count:,} local records. "
                "Normal search uses offline prices. Select Research pricing to investigate missing data. "
                "No paid API or cloud AI is required."
            ),
            background=SURFACE, foreground=MUTED, wraplength=900,
        ).pack(anchor="w", pady=(4, 0))


if __name__ == "__main__":
    CarScoutApp().mainloop()

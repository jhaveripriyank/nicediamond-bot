"""Inventory loading and search for the Nice Diamonds chatbot.

The CSV is loaded once at startup, normalised, and searched with pandas.
IMPORTANT: in the vendor export, `Price` is PRICE PER CARAT (it reconciles exactly
with RapList x (1 + Rap%/100)). Total price = Price x Weight.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

import pandas as pd

BASE_DIR = Path(__file__).parent
CSV_PATH = Path(os.environ.get("INVENTORY_CSV", BASE_DIR / "data" / "inventory.csv"))  # bundled starter file
CACHE_PATH = Path(os.environ.get("INVENTORY_CACHE", BASE_DIR / "data" / "cache" / "inventory_latest.csv"))
# A new file with fewer than this share of the current rows is treated as a truncated upload and refused.
MIN_ROW_RATIO = float(os.environ.get("INVENTORY_MIN_ROW_RATIO", "0.5"))
REQUIRED_COLUMNS = ["Vendor Stock Number", "Shape", "Weight", "Price"]
OPTIONAL_COLUMNS = [
    "Color", "Clarity", "Measurements", "Cut Grade", "Lab", "Price", "Depth %", "Table %", "Girdle Min", "Girdle Max",
    "Girdle Condition", "Culet Size", "Polish", "Symmetry", "Fluorescence Intensity", "Fluorescence Color",
    "Crown Angle", "Pavilion Angle", "Laser Inscription", "Comments", "Certificate #", "Certificate Image",
    "Diamond Image", "Pair Vendor Stock Number", "Is Matched Pair Separable", "Fancy Color",
    "Fancy Color Intensity", "Fancy Color Overtone", "VideoUrl", "Treatments",
]


class InventoryError(Exception):
    """The file is not usable as inventory (the previous data keeps being served)."""


LEADS_PATH = Path(os.environ.get("LEADS_FILE", BASE_DIR / "leads.jsonl"))
SHOW_PRICES = os.environ.get("SHOW_PRICES", "true").lower() not in ("0", "false", "no")
# Customers are quoted the CSV price plus this markup. The CSV itself is never changed.
PRICE_MARKUP = 0.10
MARKUP_FACTOR = 1 + PRICE_MARKUP

CLARITY_ORDER = ["IF", "VVS1", "VVS2", "VS1", "VS2", "SI1", "SI2", "SI3", "I1", "I2", "I3"]
COLOR_ORDER = list("DEFGHIJKLMNOPQRSTUVWXYZ")

# Vendor shape codes -> display names. Codes marked (?) are best guesses from the
# Comments column; the model also sees the raw comments, so mistakes stay visible.
SHAPE_NAMES = {
    "BR": "Round Brilliant", "MQ": "Marquise", "PS": "Pear", "RA": "Radiant", "CU": "Cushion",
    "OV": "Oval", "PR": "Princess", "HS": "Heart", "EC": "Emerald", "TR": "Trillion",
    "PSR": "Pear Rose Cut", "CMB": "Cushion Modified Brilliant", "EU": "Old European Cut",
    "CUR": "Cushion Rose Cut", "OVR": "Oval Rose Cut", "Rough": "Rough", "HEX": "Hexagon",
    "HM": "Half Moon", "Slice": "Slice", "KT": "Kite", "BRIO": "Briolette", "ROSE": "Round Rose Cut",
    "AC": "Asscher", "BG": "Baguette", "SHLD": "Shield", "TB": "Tapered Baguette",
    "TPSC": "Trapezoid", "OM": "Old Mine Cut", "BU": "Bullet", "TPMB": "Trapezoid Modified Brilliant",
    "LOZ": "Lozenge", "PRR": "Princess Rose Cut", "EPU": "Epaulette", "HSR": "Heart Rose Cut",
    "OCT": "Octagon", "RAR": "Radiant Rose Cut", "TRR": "Trillion Rose Cut", "TRI": "Triangle",
    "HORS": "Horse Head", "TRAP": "Trapezoid", "MQR": "Marquise Rose Cut", "Carre": "Square (Carre)",
    "ALPHA": "Alphabet", "HXR": "Hexagon Rose Cut", "SQEM": "Square Emerald", "STAR": "Star",
    "Coffin": "Coffin", "Golf": "Golf Club", "STK": "Star of Kites", "BUDDHA": "Buddha",
    "FISH": "Fish", "HMB": "Half Moon Brilliant", "Bead": "Bead", "ECR": "Emerald Rose Cut",
    "BFLY": "Butterfly", "BULL": "Bull Head", "PEN": "Pentagon", "PORT": "Pear Portrait",
    "SKULL": "Skull", "ELEF": "Elephant", "FLOW": "Flower", "Rose": "Rose Cut", "CB": "Cushion Brilliant",
    "CROSS": "Cross", "RNDL": "Rondelle", "XMAS": "Christmas Tree", "CUBE": "Cube", "DOG": "Dog Head",
    "Gun": "Gun", "Merc": "Mercedes Emblem", "RHOM": "Rhomboid", "WISL": "Whistle",
    "BOWL": "Bowling Pin", "CENTURY": "Century (100-Facet) Round", "DICE": "Dice", "DRGN": "Dragon",
    "FAN": "Fan", "LEO": "Leo", "OCR": "Octagon Rose Cut", "PSK": "Pear (5 Kites)", "RABB": "Rabbit",
    "SHR": "Shield Rose Cut", "TIE": "Tie", "BIRD": "Bird", "BOW": "Bow Tie", "Batman": "Batman",
    "CAIRO": "Cairo", "DCGN": "Decagon", "FIFA": "World Cup", "HAMS": "Hamsa", "HEPT": "Heptagon",
    "Mang": "Mango", "OEU": "Old European Cut", "RDR": "Round Rose Cut", "RHMB": "Rhomboid",
    "SC": "Single Cut",
}

FANCY_TOKENS = {
    "Y": "Yellow", "BN": "Brown", "BK": "Black", "GY": "Gray", "P": "Pink", "G": "Green",
    "B": "Blue", "O": "Orange", "R": "Red", "W": "White", "PL": "Purple", "V": "Violet",
}
FANCY_INTENSITY = {
    "FC": "Fancy", "FV": "Fancy Vivid", "D": "Fancy Dark", "FCD": "Fancy Deep", "I": "Fancy Intense",
    "FCL": "Fancy Light", "L": "Light", "VL": "Very Light", "F": "Faint",
}
FLUORESCENCE = {"N": "None", "F": "Faint", "M": "Medium", "S": "Strong", "VS": "Very Strong", "SL": "Slight"}
CUT_GRADES = {"EX": "Excellent", "VG": "Very Good", "G": "Good", "F": "Fair", "P": "Poor"}


def _fancy_name(code: str) -> str:
    """'BN-Y' -> 'Brown-Yellow'; 'PLish-P' -> 'Purplish-Pink'; 'YishO' -> 'Yellowish-Orange'."""
    parts = re.findall(r"([A-Z]+)(ish)?", code)
    return "-".join(FANCY_TOKENS.get(c, c) + ("ish" if ish else "") for c, ish in parts)


def _fancy_tokens(code: str) -> list[str]:
    return [FANCY_TOKENS.get(c, c).lower() for c, _ in re.findall(r"([A-Z]+)(ish)?", code)]


def _clean(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, str):
        v = v.replace("\r", " ").replace("\n", " ").strip()
        return v or None
    return v


def load_inventory(path: Path = CSV_PATH) -> pd.DataFrame:
    try:
        df = pd.read_csv(
            path, encoding="utf-8-sig", low_memory=False,
            dtype={"Vendor Stock Number": str, "Pair Vendor Stock Number": str, "Certificate #": str},
        )
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as e:
        raise InventoryError(f"not a readable CSV ({type(e).__name__}: {e})") from e
    df.columns = [str(c).strip() for c in df.columns]
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise InventoryError(f"missing required column(s): {', '.join(missing)}. Found: {', '.join(df.columns[:8])}...")
    for c in OPTIONAL_COLUMNS:  # a feed that drops an optional column still loads
        if c not in df.columns:
            df[c] = float("nan")
    df["Weight"] = pd.to_numeric(df["Weight"], errors="coerce")
    df["Price"] = pd.to_numeric(df["Price"], errors="coerce")
    df["Vendor Stock Number"] = df["Vendor Stock Number"].astype("string").str.strip()
    usable = df["Weight"].gt(0) & df["Price"].ge(0) & df["Vendor Stock Number"].notna() & df["Vendor Stock Number"].ne("")
    total_rows, bad = len(df), int((~usable).sum())
    if total_rows == 0:
        raise InventoryError("the file has no rows")
    if bad / total_rows > 0.10:
        raise InventoryError(f"{bad} of {total_rows} rows have no usable stock number, weight or price")
    df = df[usable].reset_index(drop=True)
    df.attrs["dropped_rows"] = bad
    out = pd.DataFrame(index=df.index)
    out["stock"] = df["Vendor Stock Number"].str.strip()
    out["shape_code"] = df["Shape"].astype(str).str.strip()
    out["shape"] = out["shape_code"].map(SHAPE_NAMES).fillna(out["shape_code"])
    out["is_rose"] = out["shape"].str.contains("Rose", case=False)
    out["carat"] = df["Weight"]
    out["ppc"] = df["Price"]
    out["total"] = (df["Price"] * df["Weight"]).round(2)

    color = df["Color"].astype("string").str.replace("*", "", regex=False).str.strip()
    out["color"] = color
    first = color.str[0].str.upper()
    out["color_idx"] = first.map({c: i for i, c in enumerate(COLOR_ORDER)})
    out["fancy_code"] = df["Fancy Color"].astype("string").str.strip()
    out["is_fancy"] = out["fancy_code"].notna()
    out["fancy_tokens"] = out["fancy_code"].map(lambda c: _fancy_tokens(c) if isinstance(c, str) else [])
    inten = df["Fancy Color Intensity"].astype("string").str.strip()
    out["fancy_intensity"] = inten.map(FANCY_INTENSITY)
    over = df["Fancy Color Overtone"].astype("string").str.strip()

    def fancy_display(i):
        code = out.at[i, "fancy_code"]
        if not isinstance(code, str):
            return None
        name = _fancy_name(code)
        ov = over.at[i]
        if isinstance(ov, str) and "-" not in name and re.sub(r"(ish|y)$", "", ov.lower()) not in name.lower():
            name = f"{ov} {name}"
        it = out.at[i, "fancy_intensity"]
        return f"{it} {name}" if isinstance(it, str) else f"Fancy {name}"

    out["fancy_display"] = [fancy_display(i) for i in out.index]

    out["clarity"] = df["Clarity"].astype("string").str.strip()
    out["clarity_idx"] = out["clarity"].map({c: i for i, c in enumerate(CLARITY_ORDER)})
    out["cut"] = df["Cut Grade"].astype("string").str.strip().map(CUT_GRADES)
    out["lab"] = df["Lab"].astype("string").str.strip()
    out["cert_no"] = df["Certificate #"].astype("string").str.strip()
    out["cert_image"] = df["Certificate Image"]
    out["image"] = df["Diamond Image"]
    out["video"] = df["VideoUrl"]
    out["measurements"] = df["Measurements"]
    out["treatments"] = df["Treatments"].map(
        lambda t: "; ".join(s.strip().title() for s in t.split(";")) if isinstance(t, str) else None
    )
    out["fluor"] = df["Fluorescence Intensity"].astype("string").str.strip().map(FLUORESCENCE)
    out["fluor_color"] = df["Fluorescence Color"]
    out["pair_with"] = df["Pair Vendor Stock Number"].astype("string").str.strip()
    out["pair_separable"] = df["Is Matched Pair Separable"].map({"Y": True, "N": False})
    out["comments"] = df["Comments"].map(_clean)
    out["comments_lc"] = out["comments"].fillna("").str.lower().str.replace(" and ", " & ", regex=False)
    for src, dst in [("Depth %", "depth_pct"), ("Table %", "table_pct"), ("Polish", "polish"),
                     ("Symmetry", "symmetry"), ("Girdle Min", "girdle_min"), ("Girdle Max", "girdle_max"),
                     ("Culet Size", "culet"), ("Laser Inscription", "inscription")]:
        out[dst] = df[src]
    out["crown_angle"] = df["Crown Angle"].replace(0, pd.NA)
    out["pavilion_angle"] = df["Pavilion Angle"].replace(0, pd.NA)
    out["search_text"] = (out["shape"].str.lower() + " " + out["comments_lc"])
    return out


_swap_lock = threading.Lock()


def _snapshot():
    """Inventory frame and stock-number index from the same load (never one old, one new)."""
    with _swap_lock:
        return INV, _BY_STOCK


def install(df: pd.DataFrame) -> None:
    by_stock = {s: i for i, s in df["stock"].items()}
    with _swap_lock:
        global INV, _BY_STOCK
        INV, _BY_STOCK = df, by_stock


def reload_from(path, min_ratio: float | None = None) -> dict:
    """Validate a CSV and swap it in. Raises InventoryError (previous data stays) if it looks wrong."""
    new = load_inventory(Path(path))
    ratio = MIN_ROW_RATIO if min_ratio is None else min_ratio
    current = len(INV)
    if current and len(new) < ratio * current:
        raise InventoryError(
            f"the new file has {len(new)} rows but {current} are loaded: it looks truncated "
            f"(set INVENTORY_MIN_ROW_RATIO lower if the inventory really shrank)"
        )
    install(new)
    return {"rows": int(len(new)), "dropped_rows": int(new.attrs.get("dropped_rows", 0))}


def _initial_path() -> Path:
    """Start from the last good download if there is one, otherwise the bundled starter file."""
    if CACHE_PATH.exists():
        try:
            load_inventory(CACHE_PATH)
            return CACHE_PATH
        except Exception:
            pass
    return CSV_PATH


LOADED_FROM = str(_initial_path())
INV = load_inventory(Path(LOADED_FROM))
_BY_STOCK = {s: i for i, s in INV["stock"].items()}


# ----------------------------------------------------------------------------- cards

def quoted(csv_value) -> float:
    """The price a customer sees: the CSV price plus the markup."""
    return round(float(csv_value) * MARKUP_FACTOR, 2)


def csv_total(stock_number: str):
    """The raw CSV total for internal use (sales email), or None if unknown."""
    i = _BY_STOCK.get(str(stock_number).strip())
    return None if i is None else round(float(INV.loc[i, "total"]), 2)


def expand_pairs(stock_numbers) -> list:
    """A pair is two stock numbers. If a stone is part of a pair, include its partner too."""
    out = []
    for s in stock_numbers:
        s = str(s).strip()
        for x in (s, _pair_partner(s)):
            if x and x in _BY_STOCK and x not in out:
                out.append(x)
    return out


def _pair_partner(stock: str):
    i = _BY_STOCK.get(stock)
    if i is None:
        return None
    partner = INV.loc[i, "pair_with"]
    return None if partner is None or str(partner) in ("", "<NA>", "nan") else str(partner).strip()


def _price_fields(row) -> dict:
    if not SHOW_PRICES:
        return {}
    return {"price_per_carat": quoted(row.ppc), "total_price": quoted(row.total)}


def _val(v):
    if v is None or v is pd.NA or (isinstance(v, float) and pd.isna(v)):
        return None
    if hasattr(v, "item"):
        v = v.item()
    return v


def to_card(row) -> dict:
    """Compact record used for search results and for the chat widget cards."""
    color = row.fancy_display if row.is_fancy else (_val(row.color) and f"{row.color} color")
    d = {
        "stock_number": row.stock,
        "shape": row.shape,
        "carat": float(row.carat),
        "color": color,
        "clarity": _val(row.clarity),
        "cut_grade": _val(row.cut),
        "lab": _val(row.lab),
        "measurements_mm": _val(row.measurements),
        "fluorescence": _val(row.fluor),
        "treatments": _val(row.treatments),
        "image_url": _val(row.image),
        "video_url": _val(row.video),
        "certificate_image_url": _val(row.cert_image),
        "pair_with_stock_number": _val(row.pair_with),
        "pair_separable": _val(row.pair_separable),
        "notes": _val(row.comments),
    }
    d.update(_price_fields(row))
    return {k: v for k, v in d.items() if v is not None}


def get_diamond(stock_number: str) -> dict:
    i = _BY_STOCK.get(str(stock_number).strip())
    if i is None:
        return {"error": f"No diamond with stock number {stock_number} in current inventory."}
    row = INV.loc[i]  # Series (key access only: attribute access would clash with Series.shape)
    d = to_card(next(INV.loc[[i]].itertuples()))
    extra = {
        "depth_percent": _val(row["depth_pct"]), "table_percent": _val(row["table_pct"]),
        "polish": _val(row["polish"]), "symmetry": _val(row["symmetry"]),
        "girdle": " - ".join(str(x) for x in (_val(row["girdle_min"]), _val(row["girdle_max"])) if x) or None,
        "culet": _val(row["culet"]), "crown_angle": _val(row["crown_angle"]),
        "pavilion_angle": _val(row["pavilion_angle"]), "certificate_number": _val(row["cert_no"]),
        "laser_inscription": _val(row["inscription"]), "fluorescence_color": _val(row["fluor_color"]),
    }
    d.update({k: v for k, v in extra.items() if v is not None})
    return d


# ----------------------------------------------------------------------------- search

def _as_list(v):
    if v is None:
        return []
    return [v] if isinstance(v, str) else list(v)


def search_inventory(
    shape=None, min_carat=None, max_carat=None, color_from=None, color_to=None,
    min_clarity=None, max_clarity=None, fancy_color=None, fancy_intensity=None,
    min_price_per_carat=None, max_price_per_carat=None, min_total_price=None, max_total_price=None,
    lab=None, cut_grade=None, fluorescence=None, untreated_only=False, pairs_only=False,
    has_video=False, certified_only=False, rose_cut=None, keyword=None,
    sort="best_match", limit=10,
) -> dict:
    df = INV
    m = pd.Series(True, index=df.index)
    notes = []

    # shape: match code, or word-substring of the display name
    shapes = [s.strip().lower() for s in _as_list(shape) if s and s.strip()]
    if shapes:
        sm = pd.Series(False, index=df.index)
        for s in shapes:
            sm |= (df["shape_code"].str.lower() == s) | df["shape"].str.lower().str.contains(re.escape(s), regex=True)
        if not sm.any():
            available = df["shape"].value_counts().head(25).index.tolist()
            return {"total_matches": 0, "results": [], "shape_not_found": shapes,
                    "available_shapes_sample": available,
                    "hint": "No shape matched. Try search with keyword, or one of the available shapes."}
        m &= sm
    if rose_cut is True:
        m &= df["is_rose"]
    elif rose_cut is False:
        m &= ~df["is_rose"]

    if min_carat is not None:
        m &= df["carat"] >= float(min_carat)
    if max_carat is not None:
        m &= df["carat"] <= float(max_carat)

    # white color range (D..Z), excludes fancy-colour stones automatically
    if color_from or color_to:
        lo = COLOR_ORDER.index(color_from.upper()) if color_from else 0
        hi = COLOR_ORDER.index(color_to.upper()) if color_to else len(COLOR_ORDER) - 1
        lo, hi = min(lo, hi), max(lo, hi)
        m &= df["color_idx"].between(lo, hi)

    # min_clarity = lowest acceptable grade ("VS2 or better" -> min_clarity="VS2")
    # max_clarity = best acceptable grade (rarely needed)
    if min_clarity:
        m &= df["clarity_idx"] <= CLARITY_ORDER.index(min_clarity.upper())
    if max_clarity:
        m &= df["clarity_idx"] >= CLARITY_ORDER.index(max_clarity.upper())

    fcs = [f.strip().lower() for f in _as_list(fancy_color) if f and f.strip()]
    if fcs:
        fm = pd.Series(False, index=df.index)
        for f in fcs:
            fm |= df["fancy_tokens"].map(lambda toks, f=f: f in toks)
        m &= fm
    ints = [i.strip().lower() for i in _as_list(fancy_intensity) if i and i.strip()]
    if ints:
        m &= df["fancy_intensity"].str.lower().isin(ints)

    # Customer budgets are in quoted (marked-up) prices, so compare them with the CSV price divided by the markup.
    if min_price_per_carat is not None:
        m &= df["ppc"] * MARKUP_FACTOR >= float(min_price_per_carat)
    if max_price_per_carat is not None:
        m &= df["ppc"] * MARKUP_FACTOR <= float(max_price_per_carat)
    if min_total_price is not None:
        m &= df["total"] * MARKUP_FACTOR >= float(min_total_price)
    if max_total_price is not None:
        m &= df["total"] * MARKUP_FACTOR <= float(max_total_price)

    labs = [l.strip().lower() for l in _as_list(lab) if l and l.strip()]
    if labs:
        m &= df["lab"].str.lower().isin(labs)
    cuts = [c.strip().lower() for c in _as_list(cut_grade) if c and c.strip()]
    if cuts:
        m &= df["cut"].str.lower().isin(cuts)
    fl = [f.strip().lower() for f in _as_list(fluorescence) if f and f.strip()]
    if fl:
        m &= df["fluor"].str.lower().isin(fl)

    if untreated_only:
        m &= df["treatments"].isna()
    if pairs_only:
        m &= df["pair_with"].notna()
    if has_video:
        m &= df["video"].notna()
    if certified_only:
        m &= df["lab"].notna() & df["cert_no"].notna()

    if keyword:
        for w in re.split(r"\s*,\s*|\s{2,}", keyword.lower().replace(" and ", " & ").strip()):
            if w:
                m &= df["search_text"].str.contains(re.escape(w), regex=True)

    hits = df[m]
    total = int(len(hits))
    if total == 0:
        return {"total_matches": 0, "results": [], "hint": "No exact matches. Loosen one filter (carat range, color, clarity, budget) and search again."}

    # ordering
    if sort == "price_asc":
        hits = hits.sort_values("total")
    elif sort == "price_desc":
        hits = hits.sort_values("total", ascending=False)
    elif sort == "carat_asc":
        hits = hits.sort_values("carat")
    elif sort == "carat_desc":
        hits = hits.sort_values("carat", ascending=False)
    else:  # best_match
        hits = hits.assign(
            _exact=hits["fancy_tokens"].map(len) if fcs else 0,  # single-hue stones first
            _has_img=hits["image"].isna().astype(int),
        )
        if min_carat is not None and max_carat is not None:
            mid = (float(min_carat) + float(max_carat)) / 2
            hits = hits.assign(_dist=(hits["carat"] - mid).abs())
            hits = hits.sort_values(["_exact", "_has_img", "_dist", "total"])
        elif min_carat is not None:
            hits = hits.assign(_dist=(hits["carat"] - float(min_carat)).abs())
            hits = hits.sort_values(["_exact", "_has_img", "_dist", "total"])
        else:
            hits = hits.sort_values(["_exact", "_has_img", "total"])

    limit = max(1, min(int(limit or 10), 10))
    results = [to_card(r) for r in hits.head(limit).itertuples()]
    summary = {
        "total_matches": total,
        "showing": len(results),
        "carat_range_of_matches": [float(hits["carat"].min()), float(hits["carat"].max())],
    }
    if SHOW_PRICES:
        summary["total_price_range_of_matches"] = [quoted(hits["total"].min()), quoted(hits["total"].max())]
    summary["results"] = results
    return summary


def inventory_overview(group_by: str = "shape", top: int = 15) -> dict:
    df = INV
    col = {
        "shape": "shape", "fancy_color": None, "clarity": "clarity", "color": "color",
        "lab": "lab", "treatments": "treatments", "intensity": "fancy_intensity",
    }.get(group_by, "shape")
    if group_by == "fancy_color":
        counts = df["fancy_code"].dropna().map(_fancy_name).value_counts()
    else:
        counts = df[col].value_counts()
    return {
        "total_stones": int(len(df)),
        "white_colorless_graded": int(df["color"].notna().sum()),
        "fancy_color": int(df["is_fancy"].sum()),
        "pairs_listed": int(df["pair_with"].notna().sum()),
        "with_video": int(df["video"].notna().sum()),
        "carat_range": [float(df["carat"].min()), float(df["carat"].max())],
        "distinct_shapes": int(df["shape"].nunique()),
        "grouped_by": group_by,
        "counts": {str(k): int(v) for k, v in counts.head(top).items()},
    }


# ----------------------------------------------------------------------------- leads

_lock = threading.Lock()


def record_request(stock_numbers, customer_name, contact, request_type="quote", notes=None) -> dict:
    stocks = [str(s).strip() for s in _as_list(stock_numbers)]
    unknown = [s for s in stocks if s not in _BY_STOCK]
    if unknown:
        return {"error": f"Unknown stock number(s): {', '.join(unknown)}. Confirm with search first."}
    if not customer_name or not contact:
        return {"error": "Both customer_name and contact (email or phone) are required."}
    if request_type not in ("quote", "hold", "more_info"):
        request_type = "quote"
    entry = {
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "type": request_type, "stock_numbers": stocks,
        "customer_name": str(customer_name)[:120], "contact": str(contact)[:160],
        "notes": (str(notes)[:1000] if notes else None),
    }
    with _lock, LEADS_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return {"ok": True, "message": f"{request_type} request recorded for {', '.join(stocks)}. The Nice Diamonds team will follow up."}

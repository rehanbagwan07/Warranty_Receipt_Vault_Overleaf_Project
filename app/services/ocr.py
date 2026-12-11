"""Bill analysis: OCR (RapidOCR, Tesseract fallback, PDF text) + smart field extraction."""
import re
from datetime import date, timedelta
import cv2
from flask import current_app

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None

_rapid, _rapid_failed = None, False


def _get_rapid():
    global _rapid, _rapid_failed
    if _rapid is None and not _rapid_failed:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _rapid = RapidOCR()
        except Exception:  # pragma: no cover
            _rapid_failed = True
    return _rapid


def engine_name():
    if _get_rapid(): return "RapidOCR"
    return "Tesseract" if pytesseract else None


# ---------------- OCR ----------------
def deskew(gray):
    """Straighten a tilted photo by testing angles and keeping the sharpest text rows."""
    k = 600 / max(gray.shape)
    small = cv2.resize(gray, None, fx=k, fy=k)
    inv = cv2.bitwise_not(cv2.threshold(small, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1])
    h, w = inv.shape
    best_a, best = 0, -1.0
    for a in range(-10, 11):
        M = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1)
        score = cv2.warpAffine(inv, M, (w, h)).sum(axis=1).astype(float).var()
        if score > best:
            best_a, best = a, score
    if best_a == 0:
        return gray
    H, W = gray.shape
    return cv2.warpAffine(gray, cv2.getRotationMatrix2D((W / 2, H / 2), best_a, 1), (W, H),
                          flags=cv2.INTER_CUBIC, borderValue=255)


def _load(path):
    img = cv2.imread(path)
    if img is None:
        raise ValueError("The image is unreadable or corrupted.")
    k = 1600 / max(img.shape[:2])
    return cv2.resize(img, None, fx=k, fy=k)


def _rapid_text(img):
    res, _ = _get_rapid()(img)
    if not res:
        return ""
    items = sorted(((sum(p[1] for p in b) / 4, min(p[0] for p in b), max(p[1] for p in b) - min(p[1] for p in b), t)
                    for b, t, _ in res))
    lines, cur, cy, ch = [], [], 0, 1
    for y, x, h, t in items:
        if cur and abs(y - cy) < 0.6 * ch:
            cur.append((x, t))
        else:
            if cur: lines.append(" ".join(t for _, t in sorted(cur)))
            cur, cy, ch = [(x, t)], y, max(h, 1)
    if cur: lines.append(" ".join(t for _, t in sorted(cur)))
    return "\n".join(lines)


def _tesseract_text(img):
    g = cv2.fastNlMeansDenoising(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), None, 15)
    g = cv2.adaptiveThreshold(deskew(g), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
    cmd = current_app.config.get("TESSERACT_CMD")
    if cmd: pytesseract.pytesseract.tesseract_cmd = cmd
    return pytesseract.image_to_string(g)


def pdf_text(path):
    try:
        from pypdf import PdfReader
        return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages[:3])
    except Exception:
        return ""


def process_image(path):
    """Returns (fields, text). Raises ValueError for a bad image; ({}, '') if no OCR engine could read it."""
    img = _load(path)
    text = ""
    if _get_rapid():
        try: text = _rapid_text(img)
        except Exception: text = ""
    if not text.strip() and pytesseract:
        try: text = _tesseract_text(img)
        except Exception: text = ""
    return (extract_fields(text), text) if text.strip() else ({}, "")


# ---------------- field extraction ----------------
BRANDS = ["Samsung", "LG", "Sony", "Apple", "Dell", "HP", "Lenovo", "Asus", "Acer", "Xiaomi", "Redmi", "OnePlus", "Realme",
          "Oppo", "Vivo", "Whirlpool", "Godrej", "Voltas", "Daikin", "Bosch", "Philips", "Panasonic", "Haier", "Canon",
          "Nikon", "Boat", "JBL", "Bajaj", "Havells", "Prestige", "Crompton", "Hitachi", "Carrier", "IFB", "Blue Star",
          "Motorola", "Nokia", "Microsoft", "Usha", "Orient", "Kent", "Aquaguard", "Eureka Forbes", "Hero", "Honda", "TVS",
          "Bajaj", "Yamaha", "Suzuki", "Mi", "Pigeon", "Butterfly", "Preethi", "Sleepwell", "Wakefit", "Godrej"]
PRODUCTS = {  # product type -> (keywords, category)
    "Refrigerator": (["refrigerator", "fridge"], "Appliances"),
    "Washing Machine": (["washing machine", "washer"], "Appliances"),
    "Air Conditioner": (["air conditioner", "split ac", "window ac", "inverter ac", "ac"], "Appliances"),
    "Television": (["television", "tv", "led tv", "oled", "qled"], "Electronics"),
    "Laptop": (["laptop", "notebook", "macbook", "thinkpad", "ideapad"], "Electronics"),
    "Smartphone": (["smartphone", "iphone", "galaxy", "redmi", "mobile phone", "pixel"], "Electronics"),
    "Headphones": (["headphone", "headphones", "earbuds", "earphone", "airpods", "neckband"], "Electronics"),
    "Smartwatch": (["smartwatch", "smart watch"], "Electronics"),
    "Camera": (["camera", "dslr"], "Electronics"),
    "Printer": (["printer"], "Electronics"),
    "Tablet": (["tablet", "ipad"], "Electronics"),
    "Speaker": (["speaker", "soundbar"], "Electronics"),
    "Monitor": (["monitor"], "Electronics"),
    "Microwave Oven": (["microwave"], "Appliances"),
    "Mixer Grinder": (["mixer grinder", "mixer", "grinder"], "Appliances"),
    "Water Purifier": (["water purifier", "purifier"], "Appliances"),
    "Ceiling Fan": (["ceiling fan", "fan"], "Appliances"),
    "Geyser": (["geyser", "water heater"], "Appliances"),
    "Induction Cooktop": (["induction", "cooktop"], "Appliances"),
    "Sofa": (["sofa", "couch"], "Furniture"), "Mattress": (["mattress"], "Furniture"),
    "Wardrobe": (["wardrobe"], "Furniture"), "Chair": (["chair"], "Furniture"),
    "Motorcycle": (["motorcycle", "scooter", "bike"], "Vehicles"),
    "Drill": (["drill"], "Tools"),
}
SKIP_STORE = re.compile(r"invoice|gstin|gst|tax|bill|receipt|cash memo|original|duplicate|customer|tel|phone|mob|www|http|@|cin", re.I)
SKIP_ITEM = re.compile(r"gst|tax|qty|price|total|invoice|date|serial|model|warrant|address|phone|bill|cash|card|upi|thank|"
                       r"payment|discount|saving|round|mrp|rate|amount|gstin", re.I)
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _word(kw):
    return r"(?<![A-Za-z])" + re.escape(kw) + r"s?(?![A-Za-z])"


def _mk(y, m, d):
    if y < 100: y += 2000
    try:
        dt = date(y, m, d)
    except ValueError:
        return None
    return dt if date(2000, 1, 1) <= dt <= date.today() + timedelta(days=1) else None


def find_date(text):
    cands = []
    for n, line in enumerate(text.splitlines()):
        pri = 0 if re.search(r"date|dated|\bdt\b", line, re.I) else 1
        iso = re.search(r"(\d{4})\s*-\s*(\d{1,2})\s*-\s*(\d{1,2})", line)
        if iso:
            d = _mk(*map(int, iso.groups()))
            if d: cands.append((pri, n, d))
            continue
        for m in re.finditer(r"(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})", line):
            a, b, c = map(int, m.groups())
            d = _mk(c, b, a) or _mk(c, a, b)
            if d: cands.append((pri, n, d))
        for m in re.finditer(r"(\d{1,2})(?:st|nd|rd|th)?[\s,.-]*([A-Za-z]{3,9})[\s,.-]*(\d{2,4})", line):
            mo = MONTHS.get(m.group(2)[:3].lower())
            d = mo and _mk(int(m.group(3)), mo, int(m.group(1)))
            if d: cands.append((pri, n, d))
        for m in re.finditer(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", line):
            mo = MONTHS.get(m.group(1)[:3].lower())
            d = mo and _mk(int(m.group(3)), mo, int(m.group(2)))
            if d: cands.append((pri, n, d))
    return min(cands)[2] if cands else None


def _nums(line, money_only=False):
    pat = r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+\.\d{1,2}" if money_only else r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
    return [float(x.replace(",", "")) for x in re.findall(pat, line)]


def find_amount(lines):
    bad = r"sub\s*total|gst|tax|qty|quantity|items|discount|saving|%"
    for p in (r"grand\s*total", r"net\s*(amount|payable)|amount\s*(payable|due|paid)|total\s*(amount|payable|due)", r"total"):
        for line in reversed(lines):
            if re.search(p, line, re.I) and not re.search(bad, line, re.I):
                n = _nums(line)
                if n: return n[-1]
    vals = [v for line in lines if not re.search(r"gst|tax|phone|tel|mob|invoice|serial|model|imei|%", line, re.I)
            for v in _nums(line, True)]
    return max(vals) if vals else None


def extract_fields(text):
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    low = text.lower()
    f = {"store": "", "purchase_date": find_date(text), "amount": find_amount(lines), "product": "", "brand": "",
         "serial": "", "warranty_months": 12, "category": "Others", "notes": ""}
    notes = []
    # store
    idx = -1
    for i, ln in enumerate(lines[:8]):
        if len(re.findall(r"[A-Za-z]", ln)) >= 3 and not SKIP_STORE.search(ln):
            idx = i
            s = ln.title() if ln.isupper() else ln
            f["store"] = re.sub(r"(?i)pvt\s*\.?\s*ltd\.?", "Pvt Ltd", s)[:80]
            break
    # brand + product type (earliest mention wins)
    best = None
    for b in BRANDS:
        m = re.search(_word(b), text, re.I)
        if m and (best is None or m.start() < best[0]): best = (m.start(), b)
    f["brand"] = best[1] if best else ""
    ptype, pos = None, None
    for name, (kws, _) in PRODUCTS.items():
        for kw in kws:
            m = re.search(_word(kw), text, re.I)
            if m and (pos is None or m.start() < pos): ptype, pos = name, m.start()
    if ptype: f["category"] = PRODUCTS[ptype][1]
    m = re.search(r"model\s*(?:no|number)?[\s:#.-]*([A-Za-z0-9][A-Za-z0-9/-]{3,})", text, re.I)
    model = m.group(1).upper() if m else ""
    # serial / invoice
    m = re.search(r"(?:serial\s*(?:no|number|#)?|(?<![A-Za-z])s/?n(?![A-Za-z])|imei)[\s:#.-]*([A-Za-z0-9][A-Za-z0-9-]{5,})", text, re.I)
    if m: f["serial"] = m.group(1).strip("-").upper()
    m = re.search(r"(?:invoice|inv|bill|receipt)\s*(?:no|number|#)[\s:#.-]*([A-Za-z0-9/-]{3,})", text, re.I)
    if m: notes.append("Invoice no: " + m.group(1))
    # warranty
    for i, ln in enumerate(lines):
        if re.search(r"warrant|wty|guarant", ln, re.I):
            m = re.search(r"(\d+)\s*(year|yr|month|mth)", " ".join(lines[i:i + 2]), re.I)
            if m:
                n = int(m.group(1))
                f["warranty_months"] = n if m.group(2).lower().startswith(("month", "mth")) else n * 12
                break
    else:
        if "warrant" not in low: notes.append("Warranty period not found on the bill - 12 months assumed.")
    # auto name
    name = ""
    if ptype:
        name = " ".join(x for x in (f["brand"], ptype) if x)
        if model and len(model) <= 14: name += " " + model
    else:
        for ln in lines[idx + 1:]:
            if SKIP_ITEM.search(ln) or not _nums(ln): continue
            words = re.sub(r"[\d.,₹$%/:()-]+", " ", ln).split()
            words = [w for w in words if len(w) > 1]
            if len(" ".join(words)) >= 4:
                name = " ".join(words).title()[:60]
                if f["brand"] and f["brand"].lower() not in name.lower(): name = f"{f['brand']} {name}"
                break
        if not name and f["store"]: name = "Purchase from " + f["store"]
    f["product"] = name
    f["notes"] = "\n".join(notes)
    return f


def has_data(fields):
    return bool(fields and (fields.get("store") or fields.get("purchase_date") or fields.get("amount")))

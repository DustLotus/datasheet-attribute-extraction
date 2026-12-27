"""Input loader (time plan task 2.1): one PDF in, a list of checked pages out.

Every approach (A, B, C) uses this loader, so they all see the same pages.

For each page it
  1. removes annotations (notes someone added on top of the page, like Bojay's labels), so they are not
     mistaken for the page's own text;
  2. reads the text layer;
  3. counts vector drawing operations and how much of the page is covered by images;
  4. sorts the page into one kind:
       text     normal page with a readable text layer
       drawing  text layer, but mostly line drawing (package outlines, mechanical drawings).
                The text is used, and the page is a good candidate for the vision model.
       image    almost no text layer: a scanned page, or a drawing whose text is stored as lines.
                Text comes from OCR (if Tesseract is installed); the vision model can read the image.
       blank    almost nothing on the page (for example "this page intentionally left blank")
  5. renders a page image on request.

Thresholds (measured on the 50 labelled files and Bojay's 2 drawings, 28 Nov 2026; 1,309 pages):
  TEXT_MIN_CHARS  = 50   fewer non-space characters than this means no usable text layer
  DRAWING_MIN_OPS = 500  and DRAWING_RATIO = 3: at least 500 vector operations and 3 per character
                         picks out the package-outline and mechanical pages (25 pages in the set)
  BLANK_MAX_OPS   = 50   and image cover under 10 %: a blank page

Usage:
    py -3 loader.py L06                      summary of one labelled file (by ID) or any PDF path
    py -3 loader.py L06 --page 12            print the text of one page
    py -3 loader.py --all [--csv out.csv]    summary of all 50 labelled files
    py -3 loader.py L45 --image 1            save page 1 as a PNG (300 dpi) next to the cache
"""
import argparse, csv, glob, hashlib, io, json, os, shutil, sys, time
from dataclasses import dataclass, asdict, field
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "3 Data and Labelling"
PDFS = DATA / "labelling_set" / "pdfs"
CACHE = HERE / "cache"

TEXT_MIN_CHARS = 50
DRAWING_MIN_OPS = 500
DRAWING_RATIO = 3
BLANK_MAX_OPS = 50
BLANK_MAX_IMAGE_COVER = 0.10
OCR_DPI = 300
LOADER_VERSION = 1  # bump when the rules above change, so old cache files are ignored


# ---------------- OCR (optional) ----------------
def _find_tesseract():
    exe = shutil.which("tesseract")
    for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if not exe and os.path.exists(p):
            exe = p
    if not exe:
        return None
    try:
        import pytesseract
        pytesseract.pytesseract.tesseract_cmd = exe
        return pytesseract
    except ImportError:
        return None


TESS = _find_tesseract()


def ocr_available():
    return TESS is not None


# ---------------- data ----------------
@dataclass
class Page:
    number: int            # PDF page number, starting at 1
    kind: str              # text / drawing / image / blank
    chars: int             # non-space characters in the text layer (annotations removed)
    drawing_ops: int       # vector drawing operations
    image_cover: float     # share of the page covered by images (0 to 1)
    text: str              # the text used by the approaches
    text_source: str       # text_layer / ocr / none


@dataclass
class Document:
    id: str
    path: str
    pages: list = field(default_factory=list)
    seconds: float = 0.0   # time to load

    def text(self, pages=None, markers=True):
        """All text, or only the given page numbers, with '=== Page N ===' markers."""
        out = []
        for p in self.pages:
            if pages and p.number not in pages:
                continue
            if p.text.strip():
                out.append(f"=== Page {p.number} ===\n{p.text}" if markers else p.text)
        return "\n\n".join(out)

    def pages_of_kind(self, *kinds):
        return [p.number for p in self.pages if p.kind in kinds]

    def image(self, number, dpi=150):
        """PNG bytes of one page (annotations removed)."""
        doc = pymupdf.open(self.path)
        page = doc[number - 1]
        for a in list(page.annots()):
            page.delete_annot(a)
        return page.get_pixmap(dpi=dpi).tobytes("png")

    def summary(self):
        kinds = {}
        for p in self.pages:
            kinds[p.kind] = kinds.get(p.kind, 0) + 1
        return kinds


# ---------------- loading ----------------
def classify(chars, ops, cover):
    if chars < TEXT_MIN_CHARS:
        if ops < BLANK_MAX_OPS and cover < BLANK_MAX_IMAGE_COVER:
            return "blank"
        return "image"
    if ops >= DRAWING_MIN_OPS and ops >= DRAWING_RATIO * chars:
        return "drawing"
    return "text"


def resolve(id_or_path):
    p = Path(id_or_path)
    if p.suffix.lower() == ".pdf" and p.exists():
        return p.stem, p
    hits = sorted(PDFS.glob(f"{id_or_path}_*.pdf"))
    if not hits:
        sys.exit(f"No PDF found for {id_or_path!r} in {PDFS}")
    return id_or_path, hits[0]


def _cache_file(path):
    h = hashlib.sha1(Path(path).read_bytes()).hexdigest()[:16]
    return CACHE / f"{Path(path).stem[:40]}_{h}_v{LOADER_VERSION}_{'ocr' if TESS else 'noocr'}.json"


def load(id_or_path, ocr=True, use_cache=True):
    """Load one datasheet. Returns a Document with one Page per PDF page."""
    doc_id, path = resolve(id_or_path)
    cf = _cache_file(path)
    if use_cache and cf.exists():
        d = json.loads(cf.read_text(encoding="utf-8"))
        return Document(id=doc_id, path=str(path), pages=[Page(**p) for p in d["pages"]], seconds=d["seconds"])
    t0 = time.perf_counter()
    pdf = pymupdf.open(path)
    pages = []
    for pg in pdf:
        for a in list(pg.annots()):
            pg.delete_annot(a)
        text = pg.get_text()
        chars = len("".join(text.split()))
        ops = len(pg.get_cdrawings())
        area = abs(pg.rect) or 1
        cover = min(1.0, sum(abs(pymupdf.Rect(i["bbox"]) & pg.rect) for i in pg.get_image_info()) / area)
        kind = classify(chars, ops, cover)
        source = "text_layer"
        if kind == "image":
            if ocr and TESS:
                img = pg.get_pixmap(dpi=OCR_DPI)
                from PIL import Image
                text = TESS.image_to_string(Image.open(io.BytesIO(img.tobytes("png"))))
                source = "ocr"
            else:
                text, source = "", "none"
        elif kind == "blank":
            text, source = "", "none"
        pages.append(Page(pg.number + 1, kind, chars, ops, round(cover, 3), text, source))
    secs = round(time.perf_counter() - t0, 3)
    result = Document(id=doc_id, path=str(path), pages=pages, seconds=secs)
    if use_cache:
        CACHE.mkdir(exist_ok=True)
        cf.write_text(json.dumps({"seconds": secs, "pages": [asdict(p) for p in pages]}, ensure_ascii=False),
                      encoding="utf-8")
    return result


def all_ids():
    return sorted(p.name.split("_")[0] for p in PDFS.glob("L*_*.pdf"))


# ---------------- command line ----------------
def main():
    ap = argparse.ArgumentParser(description="Input loader")
    ap.add_argument("target", nargs="?", help="labelled file ID (L06) or a PDF path")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--page", type=int)
    ap.add_argument("--image", type=int)
    ap.add_argument("--csv")
    ap.add_argument("--no-cache", action="store_true")
    a = ap.parse_args()
    print(f"OCR: {'Tesseract found' if TESS else 'not available (install Tesseract to read image pages)'}")
    if a.all:
        rows = []
        for i in all_ids():
            d = load(i, use_cache=not a.no_cache)
            s = d.summary()
            rows.append({"id": i, "pages": len(d.pages), **{k: s.get(k, 0) for k in ("text", "drawing", "image", "blank")},
                         "image_pages_without_text": sum(1 for p in d.pages if p.kind == "image" and p.text_source == "none"),
                         "seconds": d.seconds})
            print(f"{i}: {len(d.pages):4} pages  text {s.get('text', 0):4}  drawing {s.get('drawing', 0):3}  "
                  f"image {s.get('image', 0):3}  blank {s.get('blank', 0):3}  {d.seconds:6.2f} s")
        tot = {k: sum(r[k] for r in rows) for k in ("pages", "text", "drawing", "image", "blank")}
        print("TOTAL", tot)
        if a.csv:
            with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
            print("written", a.csv)
        return
    if not a.target:
        ap.error("give a file ID, a PDF path, or --all")
    d = load(a.target, use_cache=not a.no_cache)
    if a.page:
        p = d.pages[a.page - 1]
        print(f"page {p.number}: {p.kind}, {p.chars} chars, {p.drawing_ops} drawing ops, source {p.text_source}\n")
        print(p.text)
        return
    if a.image:
        CACHE.mkdir(exist_ok=True)
        out = CACHE / f"{d.id}_p{a.image}.png"
        out.write_bytes(d.image(a.image, dpi=OCR_DPI))
        print("saved", out)
        return
    print(f"{d.id}: {len(d.pages)} pages, loaded in {d.seconds} s, kinds {d.summary()}")
    for p in d.pages:
        if p.kind != "text":
            print(f"  page {p.number:3}: {p.kind:7} chars {p.chars:5}  drawing ops {p.drawing_ops:6}  "
                  f"image cover {p.image_cover:.2f}  text from {p.text_source}")


if __name__ == "__main__":
    main()

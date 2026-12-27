"""Check that every label is backed by the PDF text (an evidence check, not a correctness check).

For each label with a real value (not NOT_STATED / NOT_APPLICABLE) it looks in the PDF text for:
  - the value itself (part number, package: compared without spaces, dashes and case;
    voltage, temperature, pin count: all numbers of the value must appear close together), and
  - any also_correct answer, or the value_raw quote (compared without spaces, dashes and case).

Result per label:
  on page     found on the page the label names
  other page  found, but on another page (page number is probably off)
  not found   the value is not printed in the PDF (built, guessed or wrong; check it)
  no text     the page has no text layer (drawing or image page; cannot be checked this way)

Usage:
    py -3 check_labels.py                    summary
    py -3 check_labels.py --list             also list every label that is not 'on page'
    py -3 check_labels.py --write            also write the result into the 'evidence' column of labels.xlsx
"""
import argparse, glob, re, sys
from collections import Counter
from pathlib import Path

import openpyxl
import pymupdf

HERE = Path(__file__).resolve().parent
LABELS = HERE / "labelling_set" / "labels.xlsx"
PDFS = HERE / "labelling_set" / "pdfs"
EMPTY = {"NOT_STATED", "NOT_APPLICABLE", ""}


def norm(s):
    s = str(s or "")
    for a, b in (("−", "-"), ("–", "-"), ("—", "-"), ("÷", "-"), ("℃", "°C"), ("×", "x"), ("~", "-")):
        s = s.replace(a, b)
    return s


def compact(s):
    return re.sub(r"[\s\-_.,/#()°]", "", norm(s).lower())


def nums(s):
    return [x.lstrip("+") for x in re.findall(r"[-+]?\d+(?:\.\d+)?", norm(s).replace(",", "."))]


_cache = {}


def pages(doc_id):
    if doc_id not in _cache:
        f = glob.glob(str(PDFS / f"{doc_id}_*.pdf"))
        d = pymupdf.open(f[0])
        _cache[doc_id] = [norm(p.get_text()) for p in d]
    return _cache[doc_id]


def number_hit(text, ns, span=200):
    """All numbers (sign ignored) appear within `span` characters of each other."""
    ns = [n.lstrip("-") for n in ns]
    if not ns:
        return False
    found = [n for n in re.findall(r"\d+(?:\.\d+)?", text.replace(",", "."))]
    pos = [(m.start(), m.group()) for m in re.finditer(r"\d+(?:\.\d+)?", text.replace(",", "."))]
    want = set(ns)
    if not want <= set(found):
        return False
    first = [p for p, v in pos if v == ns[0]]
    for start in first:
        window = {v for p, v in pos if abs(p - start) <= span}
        if want <= window:
            return True
    return False


def on_page(attr, value, raw, text, also=None):
    alts = [x.strip() for x in str(also or "").split(";") if x.strip()]
    if any(found(attr, a, text) for a in [value] + alts):
        return True
    return bool(raw and len(compact(raw)) >= 3 and compact(raw) in compact(text))


def found(attr, value, text):
    if attr in ("part_number", "package_type", "component_name"):
        return len(compact(value)) >= 2 and compact(value) in compact(text)
    return number_hit(text, nums(value))



def check(row):
    value = norm(row["value"]).strip()
    if value.upper() in EMPTY:
        return "empty label"
    pg = pages(row["id"])
    p = row.get("page")
    if isinstance(p, int) and 1 <= p <= len(pg):
        if len(pg[p - 1].strip()) < 50:
            return "no text"
        if on_page(row["attribute"], value, row.get("value_raw"), pg[p - 1], row.get("also_correct")):
            return "on page"
    for i, t in enumerate(pg, 1):
        if on_page(row["attribute"], value, row.get("value_raw"), t, row.get("also_correct")):
            return f"other page (p{i})"
    return "not found"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    wb = openpyxl.load_workbook(LABELS)
    ws = wb["labels"]
    hdr = [c.value for c in ws[1]]
    if a.write and "evidence" not in hdr:
        ws.cell(1, len(hdr) + 1, "evidence").font = openpyxl.styles.Font(bold=True)
        hdr.append("evidence")
    ci = {h: i for i, h in enumerate(hdr)}
    res = Counter()
    by_attr = Counter()
    listed = []
    for r in ws.iter_rows(min_row=2):
        d = {h: (r[i].value if i < len(r) else None) for h, i in ci.items()}
        if not d["id"] or d["attribute"] == "component_name":
            continue
        out = check(d)
        kind = out.split(" (")[0]
        res[kind] += 1
        by_attr[(d["attribute"], kind)] += 1
        if kind != "on page" and kind != "empty label":
            listed.append((d["id"], d["attribute"], d["value"], d.get("page"), out))
        if a.write:
            ws.cell(r[0].row, ci["evidence"] + 1, out)
    print("Evidence check (component_name left out; it is a description, not a printed value)")
    for k, v in res.most_common():
        print(f"  {k:12} {v}")
    print()
    for attr in ("part_number", "voltage", "pin_count", "package_type", "temperature_range"):
        print(f"  {attr:18}", ", ".join(f"{k} {by_attr[(attr, k)]}" for k in ("on page", "other page", "not found", "no text", "empty label")))
    if a.list:
        print()
        for x in sorted(listed):
            print("  ", " | ".join(str(v) for v in x))
    if a.write:
        wb.save(LABELS)
        print("\nwritten to the 'evidence' column")


if __name__ == "__main__":
    sys.exit(main())

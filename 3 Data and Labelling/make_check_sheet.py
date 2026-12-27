"""Make a check sheet for AI labels nobody has checked yet, so they can be checked without being an engineer.

For each label the sheet shows the value, where it sits on the page (with the text around it and the section it is
in), the other candidates the PDF offers for the same attribute, one rule question, and warnings that say where to
look closely. You answer yes / no / unsure; apply_checks.py writes the answers back into labels.xlsx.

Usage:
    py -3 make_check_sheet.py              test labels -> labelling_set/check_sheet_test.xlsx
    py -3 make_check_sheet.py --split dev  development labels -> labelling_set/check_sheet_dev.xlsx
    py -3 make_check_sheet.py --force      overwrite a sheet that already has answers in it
"""
import argparse, re, sys
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from check_labels import EMPTY, LABELS, PDFS, check, compact, norm, nums, pages

HERE = Path(__file__).resolve().parent
ORDER = ["component_name", "part_number", "voltage", "pin_count", "package_type", "temperature_range"]
NICE = {"component_name": "component name", "part_number": "part number", "voltage": "voltage",
        "pin_count": "pin count", "package_type": "package type", "temperature_range": "temperature range"}

QUESTION = {
    "component_name": "Does this name describe the part, like the title on the first page? Any fair wording is "
                      "fine (D10).",
    "part_number": "Is it printed in the PDF like this, and does it belong to the target part? (D5)",
    "voltage": "Is it in Recommended operating conditions (not Absolute maximum ratings), written as a range, and "
               "is it the FIRST supply in that table? No table: the first supply in the features list. (D1, D2)",
    "pin_count": "Does it match the number in the package name (SOIC-8 -> 8) or the pin table? Count numbered "
                 "pins and pads; an exposed pad without a number does not count.",
    "package_type": "Is it a package name (SOIC-8, QFN-24, 0402), not a lead style (radial, THT) and not just "
                    "dimensions? (D7)",
    "temperature_range": "Is it the operating or ambient range? Not storage. Junction only if nothing else is "
                         "given (then 'max ... °C'). (D9)",
}
EMPTY_Q = ("The label says the PDF does not give a {a} ({v}). Look at 'Other candidates': if one of them fits the "
           "rule question below, answer no and write it as the correct value.\nRule: {q}")

SECTIONS = [
    ("absolute maximum", r"absolute\s+maximum|maximum\s+ratings|limiting\s+values"),
    ("recommended operating", r"recommended\s+operating|operating\s+conditions|operating\s+range"),
    ("electrical characteristics", r"electrical\s*(?:&|and)?\s*(?:optical\s+)?characteristics|dc\s+characteristics|"
                                   r"electrical\s+specification"),
    ("thermal", r"thermal\s+(?:characteristics|information|resistance)"),
    ("ordering", r"ordering\s+information|order\s+information|ordering\s+code|valid\s+part\s+numbers"),
    ("features", r"\bfeatures\b"),
]
PKG = re.compile(r"\b((?:\d{1,3}-)?(?:U-|P-|H|V|W|T|X|LF|S)?(?:LQFP|TQFP|QFP|QFN|DFN|SON|TSON|SOIC|SOP|SSOP|MSOP|TSOP|"
                 r"SOT|TO|DPAK|D2PAK|BGA|FBGA|LGA|CLGA|PLCC|DIP|PDIP|SOD|SC|HSOP|HTSOP|InSOP|WLCSP|CSP|NSOIC|SOICW|"
                 r"Minimold)(?:[-\s]?\d{1,4}[A-Z]?(?:[-xX]\d+(?:\.\d+)?)*(?:-\d+[A-Z]?)?)?)\b")
SIZE = re.compile(r"\b(0201|0402|0603|0805|1206|1210|2010|2512|2410|1005|1608|2012|3216)\b")
PINS = re.compile(r"\b(\d{1,3})[ \t]*-?[ \t]*(?:pin|pins|lead|leads|ball|balls|pad|pads|position|positions)\b"
                  r"(?!\s*(?:spacing|pitch))", re.I)
KEYS = {
    "temperature_range": re.compile(r"temperature|\bT\s?(?:A|J|C|amb|stg|opr|OPR|STG)\b", re.I),
    "voltage": re.compile(r"supply\s+voltage|operating\s+voltage|input\s+voltage|power\s+supply|"
                          r"forward\s+voltage|rated\s+voltage|working\s+voltage|reverse\s+voltage|"
                          r"\bV(?:DD|CC|IN|S|BAT|DDIO|CCQ|DD5|DD33|F|R|RRM)\w{0,6}\b"),
}


def flat(s):
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    return re.sub(r"\s+", " ", s.replace("\n", " | ")).strip()


def section_at(text, pos):
    best, where = "", -1
    for name, pat in SECTIONS:
        for m in re.finditer(pat, text[:pos], re.I):
            if m.start() > where:
                best, where = name, m.start()
    return best


def flex(value):
    c = compact(value)
    return re.compile(r"[\s\-_.,/#()°]*".join(re.escape(ch) for ch in c), re.I) if len(c) >= 2 else None


def locate(text, attr, value, also):
    """(start, end) of the label value on the page, or None."""
    answers = [value] + [x.strip() for x in str(also or "").split(";") if x.strip()]
    for v in answers:
        if attr in ("part_number", "package_type", "component_name"):
            rx = flex(v)
            m = rx.search(text) if rx else None
            if m:
                return m.start(), m.end()
        else:
            ns = [n.lstrip("-") for n in nums(v)]
            if not ns:
                continue
            pos = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\d+(?:\.\d+)?", text.replace(",", "."))]
            best = None  # the tightest place where all numbers of the value appear, in order
            for idx, (s, e, g) in enumerate(pos):
                if g != ns[0]:
                    continue
                end, last = e, idx
                for n in ns[1:]:
                    nxt = next(((j, e2) for j, (s2, e2, g2) in enumerate(pos[last + 1:], last + 1)
                                if g2 == n and s2 <= s + 200), None)
                    if nxt is None:
                        end = None
                        break
                    last, end = nxt[0], nxt[1]
                if end is not None and (best is None or end - s < best[1] - best[0]):
                    best = (s, end)
            if best:
                return best
    return None


def temp_tag(w):
    """Kind of temperature named closest before the numbers (storage, junction, ambient, operating, case)."""
    w = w.lower()
    best, where = "", -1
    for tag, pat in (("storage", r"storage|stg"), ("junction", r"junction|\btj\b|t j\b"),
                     ("ambient", r"ambient|\bta\b|tamb|t a\b"), ("operating", r"operat|topr"), ("case", r"\bcase\b|\btc\b")):
        for m in re.finditer(pat, w):
            if m.start() > where:
                best, where = tag, m.start()
    return best


def candidate_items(doc_id, attr, label_page, target, label_pos, pg=None):
    """Other places in the PDF that could answer this attribute.

    Returns dicts: text (short line), page, tag (kind of value), section, is_label, and where it is on the page:
    either span=(start, end) in the page text, or find=a string to highlight wherever it occurs on that page.
    `pg` is the list of page texts (default: check_labels.pages)."""
    pg = pg or pages(doc_id)
    order = list(range(1, len(pg) + 1))
    rec = re.compile(SECTIONS[1][1], re.I)
    order.sort(key=lambda p: (p != label_page, not rec.search(pg[p - 1]), p))
    out, seen = [], set()

    def add(p, s, e, text):
        first = re.search(r"\d", text[s:e])
        k = (p, s + first.start()) if first else (p, s)
        if k in seen:
            return
        seen.add(k)
        tag = temp_tag(text[max(0, s - 30):s + first.start()]) if first and attr == "temperature_range" else ""
        # highlight from the keyword to the end of the first two numbers
        ns = list(re.finditer(r"\d+(?:\.\d+)?", text[s:e]))[:2]
        hl_end = s + (ns[-1].end() if ns else min(40, e - s))
        here = bool(label_pos and p == label_page and s <= label_pos[0] <= e + 40)
        out.append({"text": flat(text[s:e])[:150], "page": p, "tag": tag, "section": section_at(text, s),
                    "is_label": here, "span": (s, hl_end), "find": None})

    if attr in KEYS:
        for p in order:
            t = pg[p - 1]
            for m in KEYS[attr].finditer(t):
                w = t[m.start():m.start() + 170]
                if attr == "temperature_range":
                    if not re.search(r"\d\s*(?:\|\s*)?°?\s*C\b|°C|℃", w) or not re.search(r"-\s?\d|\d{2,3}", w):
                        continue
                else:
                    if not re.search(r"(?:[1-9]\d*(?:\.\d+)?|0\.\d+)\s*(?:\|\s*)?V\b", w):
                        continue
                add(p, m.start(), m.start() + 170, t)
                if len(out) >= 7:
                    return out
    elif attr in ("pin_count", "package_type"):
        found = {}
        for p in range(1, len(pg) + 1):
            for rx in ((PKG, SIZE, PINS) if attr == "package_type" else (PINS, PKG)):
                for m in rx.finditer(pg[p - 1]):
                    tok = flat(m.group(0))
                    if rx is PKG and re.fullmatch(r"(?:SC|TO|SOD|SON)", tok):
                        continue
                    found.setdefault(tok, []).append(p)
        ranked = sorted(found.items(), key=lambda kv: (-len(set(kv[1])), kv[1][0]))
        for tok, ps in ranked[:10]:
            ps = sorted(set(ps))
            first = label_page if label_page in ps else ps[0]
            out.append({"text": f"{tok}  (p{', p'.join(map(str, ps[:6]))}{' ...' if len(ps) > 6 else ''})",
                        "page": first, "tag": "", "section": "", "is_label": False, "span": None,
                        "find": m_raw(tok)})
    elif attr == "part_number":
        t = compact(target)
        for L in range(len(t), 3, -1):
            hits = [p for p in range(1, len(pg) + 1) if t[:L] in compact(pg[p - 1])]
            if hits and L == len(t):
                out.append({"text": f"The full target {target} is printed (p{', p'.join(map(str, hits[:8]))}"
                                    f"{' ...' if len(hits) > 8 else ''}).",
                            "page": hits[0], "tag": "", "section": "", "is_label": False, "span": None, "find": t})
                break
            if hits:
                out.append({"text": f"Longest printed part of the target {target}: '{t[:L].upper()}' (p"
                                    f"{', p'.join(map(str, hits[:8]))}{' ...' if len(hits) > 8 else ''})",
                            "page": hits[0], "tag": "", "section": "", "is_label": False, "span": None,
                            "find": t[:L]})
                out.append({"text": "The full target code is NOT printed; it is built from an ordering scheme. D5: "
                                    "the label should be the printed form, with the target in also_correct.",
                            "page": None, "tag": "", "section": "", "is_label": False, "span": None, "find": None})
                break
        else:
            out.append({"text": f"No part of the target {target} is printed (check the file is the right one).",
                        "page": None, "tag": "", "section": "", "is_label": False, "span": None, "find": None})
    elif attr == "component_name":
        out.append({"text": "Page 1 begins: " + flat(pg[0])[:300], "page": 1, "tag": "", "section": "",
                    "is_label": False, "span": None, "find": None})
    return out


def m_raw(tok):
    """A package/pin token as printed (the ' | ' from line breaks removed)."""
    return tok.replace(" | ", " ")


def candidates(doc_id, attr, label_page, target, label_pos, pg=None):
    """Other places in the PDF that could answer this attribute, as short lines (for the Excel sheet)."""
    lines = []
    for c in candidate_items(doc_id, attr, label_page, target, label_pos, pg):
        if c["span"] is None:
            lines.append(c["text"])
            continue
        tags = ", ".join(x for x in (c["tag"], c["section"]) if x)
        lines.append(f"p{c['page']}{' [' + tags + ']' if tags else ''}: {c['text']}"
                     f"{'   <- the label' if c['is_label'] else ''}")
    return lines


def pins_in_pkg(pkg):
    pkg = re.sub(r"\(.*?\)", "", str(pkg or "")).strip()
    if not pkg or pkg.upper() in EMPTY or re.fullmatch(r"\d+", pkg):
        return None
    if re.fullmatch(r"(?:SOT|TO|SC|SOD|DO)-?\d+", pkg, re.I):
        return None
    m = re.search(r"-(\d{1,3})[A-Z]?$", pkg) or re.search(r"(\d{1,3})-[A-Z]", pkg) or \
        re.search(r"[A-Za-z][-\s]?(\d{1,3})[A-Z]?\b(?!.*[A-Za-z][-\s]?\d)", pkg)
    return int(m.group(1)) if m else None


def warnings(d, ctx, sec, cands, labels_of_file, before=""):
    attr, value = d["attribute"], norm(d["value"]).strip()
    w = []
    ev = check(d) if attr != "component_name" else "on page"
    if ev.startswith("not found"):
        w.append("The value is not printed in the PDF.")
    elif ev.startswith("other page"):
        w.append(f"The value is printed on another page than the label says ({ev}).")
    elif ev == "no text":
        w.append("This page is an image: open the PDF page and look.")
    if d.get("unsure") == "yes":
        w.append("The AI marked this label unsure.")
    low = before.lower()
    if value.upper() in EMPTY:
        if cands and attr not in ("component_name", "part_number"):
            w.append("The label says not stated, but the PDF has candidates: check them.")
        return w
    if attr == "temperature_range":
        kind = temp_tag(before)  # the kind of temperature named on the label's own line
        ok_kind = kind in ("ambient", "operating")
        if kind == "storage":
            w.append("The label is a STORAGE temperature (rule D9: use the operating or ambient range).")
        elif kind == "junction":
            w.append("The label is a JUNCTION temperature: only right if the PDF gives no operating or ambient "
                     "range (then write 'max ... °C' if only a maximum is given).")
        elif kind == "case":
            w.append("The label is a CASE temperature: check the PDF has no operating or ambient range.")
        if sec == "absolute maximum" and not ok_kind:
            w.append("The value is in the Absolute maximum ratings section.")
        kinds = {c.split("[")[1].split(",")[0].split("]")[0] for c in cands if "[" in c}
        if not ok_kind and len(kinds & {"storage", "junction", "ambient", "operating", "case"}) >= 2:
            w.append("The PDF gives several kinds of temperature: make sure the label is the operating/ambient one.")
    if attr == "voltage":
        if sec in ("absolute maximum", "electrical characteristics"):
            w.append(f"The value is in the {sec.capitalize()} section, not Recommended operating conditions.")
        if re.search(r"\babsolute\b|\bmaximum ratings\b", low):
            w.append("'absolute maximum' appears just before the value.")
        if " to " not in value and "VAC" not in value:
            w.append("Single value: D1 prefers a range if the PDF gives one.")
    if attr in ("voltage", "temperature_range"):
        n = [float(x) for x in nums(value)]
        if len(n) == 2 and n[0] > n[1]:
            w.append("The range is reversed (lower number is larger).")
    if attr == "pin_count":
        pk = pins_in_pkg(labels_of_file.get("package_type"))
        if pk and value.isdigit() and int(value) != pk:
            w.append(f"The package label ({labels_of_file.get('package_type')}) suggests {pk} pins.")
    if attr == "package_type" and re.search(r"\d+(?:\.\d+)?\s*x\s*\d", value):
        w.append("Looks like dimensions, not a package name (D7).")
    return w


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", choices=["test", "dev"], default="test")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    out_path = HERE / "labelling_set" / f"check_sheet_{a.split}.xlsx"
    if out_path.exists() and not a.force:
        ws0 = openpyxl.load_workbook(out_path, read_only=True)["check"]
        hdr0 = [c.value for c in next(ws0.iter_rows(max_row=1))]
        col = hdr0.index("correct?")
        if any(r[col] for r in ws0.iter_rows(min_row=2, values_only=True)):
            sys.exit(f"{out_path.name} already has answers. Run apply_checks.py first, or use --force to overwrite.")

    ws = openpyxl.load_workbook(LABELS, read_only=True)["labels"]
    rows = ws.iter_rows(values_only=True)
    hdr = next(rows)
    labels = [dict(zip(hdr, r)) for r in rows if r[0]]
    by_file = {}
    for d in labels:
        by_file.setdefault(d["id"], {})[d["attribute"]] = d["value"]
    todo = [d for d in labels if d["split"] == a.split and d["status"] == "not checked yet"]
    todo.sort(key=lambda d: (d["id"], ORDER.index(d["attribute"])))

    wb = openpyxl.Workbook()
    sh = wb.active
    sh.title = "check"
    cols = ["id", "attribute", "label value", "also correct", "page", "pdf file", "where the label sits on the page",
            "section", "other candidates in the PDF", "question", "warnings", "look", "correct?",
            "correct value (only if no)", "your note"]
    sh.append(cols)
    for d in todo:
        pg = pages(d["id"])
        p = d["page"] if isinstance(d["page"], int) and 1 <= d["page"] <= len(pg) else None
        value = norm(d["value"]).strip()
        pos, ctx, sec, before = None, "", "", ""
        if p and value.upper() not in EMPTY:
            pos = locate(pg[p - 1], d["attribute"], value, d["also_correct"])
            if pos:
                t = pg[p - 1]
                before = t[max(0, pos[0] - 120):pos[0]]
                ctx = flat(t[max(0, pos[0] - 200):pos[0]] + " >>" + t[pos[0]:pos[1]] + "<< " + t[pos[1]:pos[1] + 250])
                sec = section_at(t, pos[0])
            elif d["attribute"] != "component_name":
                ctx = "(not found on this page" + (f"; quote in labels: {d['value_raw']}" if d["value_raw"] else "") + ")"
        if d["attribute"] == "component_name":
            ctx = d["value_raw"] or ""
        cands = candidates(d["id"], d["attribute"], p, d["target_part"], pos)
        q = QUESTION[d["attribute"]]
        if value.upper() in EMPTY:
            q = EMPTY_Q.format(a=NICE[d["attribute"]], v=value, q=q)
        warn = warnings(d, ctx, sec, cands, by_file[d["id"]], before)
        f = next(iter(PDFS.glob(f"{d['id']}_*.pdf")))
        sh.append([d["id"], d["attribute"], d["value"], d["also_correct"], d["page"], f.name, ctx, sec,
                   "\n".join(cands), q, "\n".join("- " + x for x in warn), "closely" if warn else "quick",
                   None, None, None])
        c = sh.cell(sh.max_row, 6)
        c.hyperlink = f"pdfs/{f.name}"
        c.font = Font(color="0563C1", underline="single")

    # layout
    widths = [6, 16, 24, 20, 6, 18, 60, 16, 60, 45, 40, 8, 10, 22, 30]
    for i, wdt in enumerate(widths, 1):
        sh.column_dimensions[openpyxl.utils.get_column_letter(i)].width = wdt
    for c in sh[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="D9D9D9")
        c.alignment = Alignment(wrap_text=True, vertical="top")
    for c in sh[1][12:]:
        c.fill = PatternFill("solid", fgColor="FFE699")
    shade, last = False, None
    for r in sh.iter_rows(min_row=2):
        if r[0].value != last:
            shade, last = not shade, r[0].value
        base = "F7F7F7" if shade else "FFFFFF"
        for c in r[:12]:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            c.fill = PatternFill("solid", fgColor=base)
        if r[11].value == "closely":
            r[10].fill = r[11].fill = PatternFill("solid", fgColor="FCE4D6")
        for c in r[12:]:
            c.fill = PatternFill("solid", fgColor="FFF2CC")
            c.alignment = Alignment(wrap_text=True, vertical="top")
    dv = DataValidation(type="list", formula1='"yes,no,unsure"', allow_blank=True)
    sh.add_data_validation(dv)
    dv.add(f"M2:M{sh.max_row}")
    sh.freeze_panes = "C2"
    sh.auto_filter.ref = sh.dimensions

    rd = wb.create_sheet("how to check")
    for line in [
        f"Check sheet for the {len(todo)} {a.split} labels that nobody has checked yet. Made by make_check_sheet.py.",
        "",
        "You do not judge whether a number is plausible. You check that the label took the right line of the PDF, "
        "using the words around it and the rule question.",
        "",
        "For each row:",
        "1. Read 'where the label sits on the page'. The value is marked >>like this<<. 'section' says which part of "
        "the datasheet it is in (for example Recommended operating or Absolute maximum).",
        "2. Read 'other candidates in the PDF'. These are other lines that could answer the same attribute, with the "
        "page and the kind of value in [brackets]. '<- the label' marks the line the label uses.",
        "3. Answer the question in 'question' with the rule. Use the warnings to see where to look closely.",
        "4. Fill in 'correct?': yes = the label is right; no = it is wrong (write the right value in the next "
        "column, in the same format: '1.7 to 3.6 V', '-40 to 85 °C', 'SOIC-8', '8', NOT_STATED); unsure = the PDF "
        "or the rules do not decide it (the scorer then leaves it out).",
        "5. Open the PDF (click 'pdf file') only when the text is not enough, or a warning says the page is an image.",
        "",
        "Rows marked look = closely have warnings. Rows marked quick have none and usually take a few seconds.",
        "You can stop at any time. When done (or part done), run:  py -3 apply_checks.py",
        "That writes your answers into labels.xlsx (status checked, labelled_by ai_checked) and counts the corrections.",
        "If a case is not covered by the rules, write it in 'your note' and answer unsure: we decide it together.",
    ]:
        rd.append([line])
    rd.column_dimensions["A"].width = 130
    for r in rd.iter_rows():
        r[0].alignment = Alignment(wrap_text=True)
    wb.save(out_path)
    n_close = sum(1 for r in sh.iter_rows(min_row=2, values_only=True) if r[11] == "closely")
    print(f"written {out_path.name}: {len(todo)} labels, {n_close} to look at closely, {len(todo) - n_close} quick")


if __name__ == "__main__":
    main()

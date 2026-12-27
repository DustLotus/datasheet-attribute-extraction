"""Label checker: check AI labels one at a time, with the PDF page and the value highlighted next to the question.

Start it by double-clicking 'Start label checker.bat' (or run: py -3 check_app.py). It opens in your browser.
Every answer is saved at once in labelling_set/check_answers_<split>.json, so you can stop at any time.
The 'Write answers to labels.xlsx' button (or py -3 apply_checks.py) puts the answers into labels.xlsx.

Options:
    --split dev       check the development labels instead of the test labels
    --port 8765       port for the local page
    --no-browser      do not open the browser
"""
import argparse, datetime, json, re, socket, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import openpyxl
import pymupdf

import apply_checks
import make_check_sheet as M
from check_labels import EMPTY, LABELS, PDFS, norm

HERE = Path(__file__).resolve().parent
SET = HERE / "labelling_set"
LOCK = threading.Lock()          # PyMuPDF is not thread-safe: one PDF job at a time
SAVE_LOCK = threading.Lock()

ASK = {
    "component_name": ("Does this describe what the part is?",
                       "Any fair wording is fine (rule D10). Compare it with the title on page 1."),
    "part_number": ("Is this the part number as printed in the PDF, and does it belong to the target {target}?",
                    "Rule D5: as printed. If the full order code is only built from an ordering table, the printed "
                    "base part is right."),
    "voltage": ("Is the highlighted value the supply voltage from the Recommended operating conditions?",
                "Rules D1, D2: a range (min to max), not the typical value. The first supply in that table. Not "
                "Absolute maximum ratings. If there is no such table: the first supply in the features list."),
    "pin_count": ("Does the part have this many pins?",
                  "Compare with the package name (SOIC-8 means 8) or the pin table. Numbered pins and pads count; "
                  "an exposed pad without a number does not."),
    "package_type": ("Is the highlighted text the package of this part?",
                     "Rule D7: a package name like SOIC-8, QFN-24 or 0402. Not a lead style (radial, THT) and not "
                     "just dimensions."),
    "temperature_range": ("Is the highlighted range the operating (or ambient) temperature?",
                          "Rule D9: not storage (Tstg). Junction (Tj) only if nothing else is given; then write it "
                          "as 'max 150 °C'."),
}
EMPTY_ASK = ("The label says this PDF gives no {nice}. Is that right?",
             "Look at 'Other options in this PDF'. If one of them fits the rule, click Wrong and type it. Rule: {hint}")
FORMAT = {"voltage": "1.7 to 3.6 V   ·   3.3 V   ·   250 VAC", "temperature_range": "-40 to 85 °C   ·   max 150 °C",
          "pin_count": "8", "package_type": "SOIC-8   ·   QFN-24   ·   0402", "part_number": "as printed in the PDF",
          "component_name": "short description, e.g. 'LDO voltage regulator'"}
# 1:1 character clean-up, so positions in the text still match the character boxes on the page
TR = str.maketrans({"−": "-", "–": "-", "—": "-", "÷": "-", "×": "x", "~": "-", "℃": "C"})


# ---------------------------------------------------------------- PDF access
DOCS, PTEXT, PNG = {}, {}, {}


def doc(lid):
    if lid not in DOCS:
        DOCS[lid] = pymupdf.open(next(PDFS.glob(f"{lid}_*.pdf")))
    return DOCS[lid]


def page_text(lid, p):
    """(text, boxes): the page text and, for every character, its box on the page (None at line ends)."""
    key = (lid, p)
    if key not in PTEXT:
        page = doc(lid)[p - 1]
        flags = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_MEDIABOX_CLIP
        d = page.get_text("rawdict", flags=flags)
        rot = page.rotation_matrix
        chars, boxes = [], []
        for b in d["blocks"]:
            if b.get("type") != 0:
                continue
            for line in b["lines"]:
                for span in line["spans"]:
                    for c in span["chars"]:
                        ch = c["c"] if len(c["c"]) == 1 else "?"
                        chars.append(ch)
                        r = pymupdf.Rect(c["bbox"]) * rot
                        boxes.append((r.x0, r.y0, r.x1, r.y1))
                chars.append("\n")
                boxes.append(None)
        PTEXT[key] = ("".join(chars).translate(TR), boxes)
    return PTEXT[key]


def all_texts(lid):
    return [page_text(lid, p)[0] for p in range(1, doc(lid).page_count + 1)]


def prefetch(lid):
    try:
        with LOCK:
            all_texts(lid)
    except Exception:
        pass


def page_png(lid, p, dpi=144):
    key = (lid, p, dpi)
    if key not in PNG:
        if len(PNG) > 60:
            PNG.pop(next(iter(PNG)))
        PNG[key] = doc(lid)[p - 1].get_pixmap(dpi=dpi).tobytes("png")
    return PNG[key]


def spans_to_boxes(lid, p, spans):
    _, bx = page_text(lid, p)
    out = []
    for s, e in spans:
        cur = None
        for k in range(max(0, s), min(e, len(bx))):
            b = bx[k]
            if b is None:
                if cur:
                    out.append(cur)
                cur = None
                continue
            if cur is None:
                cur = list(b)
            elif b[1] > cur[3] + 2 or b[3] < cur[1] - 2:
                out.append(cur)
                cur = list(b)
            else:
                cur = [min(cur[0], b[0]), min(cur[1], b[1]), max(cur[2], b[2]), max(cur[3], b[3])]
        if cur:
            out.append(cur)
    return out


def find_boxes(lid, p, find):
    text, _ = page_text(lid, p)
    rx = M.flex(find)
    spans = [(m.start(), m.end()) for m in rx.finditer(text)][:12] if rx else []
    return spans_to_boxes(lid, p, spans)


# ---------------------------------------------------------------- labels and answers
class Store:
    def __init__(self, split):
        self.split = split
        self.path = SET / f"check_answers_{split}.json"
        self.answers = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        imported = 0
        for (lid, attr), a in apply_checks.answers_from_sheet(split).items():  # answers typed in the Excel sheet
            k = f"{lid}|{attr}"
            if k not in self.answers:
                self.answers[k] = {"answer": a["answer"], "value": a["value"], "note": a["note"],
                                   "label_value": a["label_value"], "saved": "from the Excel check sheet"}
                imported += 1
        if imported:
            self.save()
            print(f"imported {imported} answers from the Excel check sheet")
        self.load_labels()

    def load_labels(self):
        ws = openpyxl.load_workbook(LABELS, read_only=True)["labels"]
        rows = ws.iter_rows(values_only=True)
        hdr = next(rows)
        labels = [dict(zip(hdr, r)) for r in rows if r[0]]
        self.by_file = {}
        for d in labels:
            self.by_file.setdefault(d["id"], {})[d["attribute"]] = d["value"]
        self.items = [d for d in labels if d["split"] == self.split and
                      (d["status"] == "not checked yet" or f"{d['id']}|{d['attribute']}" in self.answers)]
        self.items.sort(key=lambda d: (d["id"], M.ORDER.index(d["attribute"])))

    def key(self, i):
        d = self.items[i]
        return f"{d['id']}|{d['attribute']}"

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.answers, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def set(self, i, answer, value, note):
        with SAVE_LOCK:
            k = self.key(i)
            if answer == "clear":
                self.answers.pop(k, None)
            else:
                self.answers[k] = {"answer": answer, "value": (value or "").strip() or None,
                                   "note": (note or "").strip() or None, "label_value": self.items[i]["value"],
                                   "saved": datetime.datetime.now().isoformat(timespec="seconds")}
            self.save()

    def summary(self):
        marks = [self.answers.get(self.key(i), {}).get("answer") for i in range(len(self.items))]
        brief = [{"i": i, "id": d["id"], "attr": d["attribute"], "nice": M.NICE[d["attribute"]],
                  "value": d["value"], "answer": marks[i]} for i, d in enumerate(self.items)]
        c = {k: marks.count(k) for k in ("yes", "no", "unsure")}
        return {"split": self.split, "items": brief, "counts": c, "total": len(self.items)}


def detail(store, i):
    d = store.items[i]
    lid, attr = d["id"], d["attribute"]
    pg = all_texts(lid)
    n = len(pg)
    value = norm(d["value"]).strip()
    empty = value.upper() in EMPTY
    lp = d["page"] if isinstance(d["page"], int) and 1 <= d["page"] <= n else None
    pos, fp = None, None
    if attr == "component_name":
        rx = M.flex(d["value_raw"] or "") if d["value_raw"] else None
        for p in ([lp] if lp else []) + [x for x in range(1, min(n, 3) + 1) if x != lp]:
            m = rx.search(pg[p - 1]) if rx else None
            if m:
                pos, fp = (m.start(), m.end()), p
                break
    elif not empty:
        for p in ([lp] if lp else []) + [x for x in range(1, n + 1) if x != lp]:
            q = M.locate(pg[p - 1], attr, value, d["also_correct"])
            if q:
                pos, fp = q, p
                break
    ctx = {"before": "", "match": "", "after": "", "section": ""}
    before60, sec = "", ""
    if pos:
        t = pg[fp - 1]
        s, e = pos
        if attr in ("voltage", "temperature_range"):  # include a minus sign and the unit in the highlight
            if s > 0 and t[s - 1] == "-":
                s -= 1
            u = re.match(r"\s*(?:\|\s*)?(?:°\s*C|C\b|VAC\b|V\b)", t[e:e + 8])
            if u:
                e += u.end()
            pos = (s, e)
        sec = M.section_at(t, s)
        ctx = {"before": M.flat(t[max(0, s - 140):s]), "match": M.flat(t[s:e]), "after": M.flat(t[e:e + 180]),
               "section": sec}
        before60 = t[max(0, s - 120):s]
    cands = M.candidate_items(lid, attr, fp or lp, d["target_part"], pos, pg=pg)
    lines = []
    for c in cands:
        tags = ", ".join(x for x in (c["tag"], c["section"]) if x)
        lines.append(c["text"] if c["span"] is None else f"p{c['page']}{' [' + tags + ']' if tags else ''}: {c['text']}")
    ctx_flat = f"{ctx['before']} >>{ctx['match']}<< {ctx['after']}" if pos else ""
    warns = M.warnings(d, ctx_flat, sec, lines, store.by_file[lid], before60)
    if lp and fp and fp != lp:
        warns.insert(0, f"The label says page {lp}, but the value is printed on page {fp}.")
    image_page = bool(lp and len(pg[lp - 1].strip()) < 50)
    q, h = ASK[attr]
    q = q.format(target=d["target_part"])
    if empty:
        q, h = EMPTY_ASK[0].format(nice=M.NICE[attr]), EMPTY_ASK[1].format(hint=h)
    return {
        "i": i, "total": len(store.items), "id": lid, "attribute": attr, "nice": M.NICE[attr], "value": d["value"],
        "also": d["also_correct"], "page": lp, "found_page": fp, "n_pages": n, "target": d["target_part"],
        "pdf": next(PDFS.glob(f"{lid}_*.pdf")).name, "question": q, "hint": h, "format": FORMAT[attr],
        "warnings": warns, "context": ctx, "label_span": pos, "empty": empty, "image_page": image_page,
        "unsure_label": d.get("unsure") == "yes", "comment": d.get("comment"),
        "cands": [{k: c[k] for k in ("text", "page", "tag", "section", "is_label", "span", "find")} for c in cands],
        "answer": store.answers.get(store.key(i)),
    }


# ---------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    store = None

    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", code=200):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if ctype == "application/json" else "max-age=3600")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        st = self.store
        try:
            if u.path == "/":
                return self.send(PAGE, "text/html; charset=utf-8")
            if u.path == "/api/state":
                return self.send(st.summary())
            if u.path == "/api/item":
                i = int(q["i"])
                with LOCK:
                    out = detail(st, i)
                self.send(out)
                nxt = st.items[(i + 1) % len(st.items)]["id"]
                if nxt != out["id"]:  # read the next file's pages now, so the next label opens fast
                    threading.Thread(target=prefetch, args=(nxt,), daemon=True).start()
                return
            if u.path == "/api/page":
                with LOCK:
                    return self.send(page_png(q["id"], int(q["p"])), "image/png")
            if u.path == "/api/pageinfo":
                with LOCK:
                    pg = doc(q["id"])[int(q["p"]) - 1]
                    return self.send({"w": pg.rect.width, "h": pg.rect.height, "n": doc(q["id"]).page_count})
            if u.path == "/api/boxes":
                with LOCK:
                    lid, p = q["id"], int(q["p"])
                    if "s" in q:
                        return self.send(spans_to_boxes(lid, p, [(int(q["s"]), int(q["e"]))]))
                    return self.send(find_boxes(lid, p, q.get("find", "")))
            if u.path.startswith("/pdf/"):
                lid = u.path.split("/")[2]
                return self.send(next(PDFS.glob(f"{lid}_*.pdf")).read_bytes(), "application/pdf")
            self.send({"error": "not found"}, code=404)
        except Exception as e:  # show the problem in the page instead of crashing
            self.send({"error": f"{type(e).__name__}: {e}"}, code=500)

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        st = self.store
        try:
            if u.path == "/api/answer":
                st.set(int(body["i"]), body["answer"], body.get("value"), body.get("note"))
                return self.send(st.summary())
            if u.path == "/api/apply":
                out = []
                try:
                    apply_checks.apply(apply_checks.collect(st.split), st.split, say=out.append)
                except apply_checks.Blocked as e:
                    out.append(str(e))
                return self.send({"text": "\n".join(out)})
            self.send({"error": "not found"}, code=404)
        except Exception as e:
            self.send({"error": f"{type(e).__name__}: {e}"}, code=500)


def free_port(start):
    for p in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise SystemExit("no free port found")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", choices=["test", "dev"], default="test")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    Handler.store = Store(a.split)
    port = free_port(a.port)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"Label checker ({a.split} labels: {len(Handler.store.items)}) is running at {url}")
    print("Answers are saved as you go. Close this window (or press Ctrl+C) to stop.")
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Label checker</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#f3f4f6;--card:#fff;--ink:#1f2328;--muted:#5f6b7a;--line:#d9dee5;--accent:#2563eb;
--ok:#1a7f37;--okbg:#dcfce7;--bad:#c62828;--badbg:#fde2e2;--warn:#8a5a00;--warnbg:#fff4cc;--mark:#ffe066}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;font:14px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--ink);
display:flex;flex-direction:column}
button{font:inherit;cursor:pointer}
header{display:flex;align-items:center;gap:14px;padding:8px 16px;background:var(--card);border-bottom:1px solid var(--line)}
header h1{font-size:15px;margin:0;font-weight:600;white-space:nowrap}
.bar{flex:1;max-width:380px;height:8px;background:#e5e7eb;border-radius:4px;overflow:hidden;display:flex}
.bar i{display:block;height:100%}
.counts{color:var(--muted);font-size:13px;white-space:nowrap}
.spacer{flex:1}
.ghost{background:none;border:1px solid var(--line);border-radius:6px;padding:5px 10px;color:var(--ink)}
.ghost:hover{background:#f6f8fa}
main{flex:1;display:flex;min-height:0}
#viewer{flex:1.4;display:flex;flex-direction:column;min-width:0;border-right:1px solid var(--line)}
.vbar{display:flex;align-items:center;gap:6px;padding:6px 10px;background:var(--card);border-bottom:1px solid var(--line)}
.vbar .pg{min-width:110px;text-align:center;color:var(--muted)}
.vbar a{color:var(--accent);text-decoration:none;margin-left:auto}
#scroll{flex:1;overflow:auto;overflow-y:scroll;background:#5b6068;padding:18px}
#wrap{position:relative;margin:0 auto;background:#fff;box-shadow:0 2px 10px rgba(0,0,0,.45)}
#wrap img{display:block;width:100%;height:auto}
.box{position:absolute;border:2px solid #d99a00;background:rgba(255,208,0,.32);border-radius:2px;pointer-events:none}
.box.cand{border-color:#2563eb;background:rgba(37,99,235,.18)}
.imgnote{position:absolute;left:12px;top:12px;background:var(--warnbg);color:var(--warn);padding:4px 8px;border-radius:4px;font-size:12px}
#panel{flex:1;min-width:400px;max-width:640px;overflow-y:auto;overflow-x:hidden;padding:14px 16px 28px;display:flex;flex-direction:column;gap:12px}
.nav{display:flex;align-items:center;gap:8px}
.nav select{flex:1;min-width:0;font:inherit;padding:5px 6px;border:1px solid var(--line);border-radius:6px;background:#fff}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.file{color:var(--muted);font-size:13px}
.file b{color:var(--ink)}
.attr{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin-top:6px}
.value{font-size:24px;font-weight:600;margin:2px 0 2px;word-break:break-word}
.also{font-size:13px;color:var(--muted)}
.q{font-size:16px;font-weight:600}
.hint{color:var(--muted);margin-top:4px}
.warns{background:var(--warnbg);border:1px solid #f0d58a;color:#5c4100;border-radius:10px;padding:10px 14px}
.warns ul{margin:4px 0 0;padding-left:18px}
.ctx{font-size:13px;color:#3b4450;word-break:break-word}
.ctx mark{background:var(--mark);padding:1px 2px;border-radius:2px;color:#000;font-weight:600}
.sec{display:inline-block;font-size:12px;margin-bottom:6px}
h3{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 0 6px;font-weight:600}
.cand{display:block;width:100%;text-align:left;background:#fff;border:1px solid var(--line);border-radius:8px;
padding:7px 9px;margin-top:6px;font-size:13px;color:var(--ink);word-break:break-word}
.cand:hover{border-color:var(--accent);background:#f5f8ff}
.cand.here{border-color:#d99a00;background:#fffbea}
.cand.static{cursor:default}
.cand .p{font-weight:600;color:var(--accent);margin-right:6px}
.tag{display:inline-block;font-size:11px;padding:0 6px;border-radius:9px;margin-right:4px;background:#eef1f4;color:#3b4450}
.tag.storage,.tag.absolute-maximum{background:#fde2e2;color:#9b1c1c}
.tag.junction{background:#ede9fe;color:#5b21b6}
.tag.ambient,.tag.operating,.tag.recommended-operating{background:#dcfce7;color:#166534}
.tag.electrical-characteristics{background:#fff4cc;color:#7a5200}
.answers{display:flex;gap:8px}
#ansCard{position:sticky;bottom:0;z-index:2;box-shadow:0 -6px 16px rgba(0,0,0,.08);margin-top:auto}
.ans{flex:1;padding:12px 6px;border-radius:10px;border:2px solid var(--line);background:#fff;font-weight:600;font-size:15px}
.ans small{display:block;font-weight:400;color:var(--muted);font-size:11px}
.ans.yes:hover,.ans.yes.on{border-color:var(--ok);background:var(--okbg)}
.ans.no:hover,.ans.no.on{border-color:var(--bad);background:var(--badbg)}
.ans.unsure:hover,.ans.unsure.on{border-color:#b7791f;background:var(--warnbg)}
.fix{display:none;margin-top:10px}
.fix.show{display:block}
.fix label,.note label{font-size:12px;color:var(--muted)}
input[type=text]{width:100%;font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:8px}
input[type=text]:focus{outline:2px solid #bfd3ff;border-color:var(--accent)}
.row{display:flex;gap:8px;margin-top:4px}
.save{background:var(--accent);color:#fff;border:none;border-radius:8px;padding:0 14px}
.note{margin-top:10px}
.saved{font-size:12px;color:var(--ok);min-height:18px;margin-top:6px}
.keys{font-size:12px;color:var(--muted)}
kbd{border:1px solid var(--line);border-bottom-width:2px;border-radius:4px;padding:0 4px;font-size:11px;background:#fff}
#modal{position:fixed;inset:0;background:rgba(0,0,0,.35);display:none;align-items:center;justify-content:center}
#modal.show{display:flex}
#modal .card{max-width:720px;width:90%}
#modal pre{white-space:pre-wrap;font-size:12px;max-height:60vh;overflow:auto;background:#f6f8fa;padding:10px;border-radius:6px}
.err{color:var(--bad)}
</style></head>
<body>
<header>
  <h1>Label checker</h1>
  <div class="bar" title="green = correct, red = wrong, amber = unsure"><i id="bOk" style="background:#2da44e"></i><i id="bNo" style="background:#d1242f"></i><i id="bUn" style="background:#d4a72c"></i></div>
  <span class="counts" id="counts"></span>
  <span class="spacer"></span>
  <button class="ghost" id="nextOpen" title="Jump to the next label without an answer">Next unanswered</button>
  <button class="ghost" id="apply" title="Write all answers into labels.xlsx">Write answers to labels.xlsx</button>
</header>
<main>
  <section id="viewer">
    <div class="vbar">
      <button class="ghost" id="pPrev" title="Previous page ( [ )">&#9664;</button>
      <span class="pg" id="pgLabel"></span>
      <button class="ghost" id="pNext" title="Next page ( ] )">&#9654;</button>
      <button class="ghost" id="zOut" title="Zoom out">&minus;</button>
      <button class="ghost" id="zIn" title="Zoom in">+</button>
      <button class="ghost" id="toLabel" title="Back to the label's page">Back to the label</button>
      <a id="openPdf" target="_blank">Open the whole PDF &#8599;</a>
    </div>
    <div id="scroll"><div id="wrap"><img id="img" alt=""></div></div>
  </section>
  <section id="panel">
    <div class="nav">
      <button class="ghost" id="prev" title="Previous label (Left arrow)">&#9664;</button>
      <select id="list"></select>
      <button class="ghost" id="next" title="Next label (Right arrow)">&#9654;</button>
    </div>
    <div class="card">
      <div class="file" id="file"></div>
      <div class="attr" id="attr"></div>
      <div class="value" id="value"></div>
      <div class="also" id="also"></div>
    </div>
    <div class="card">
      <div class="q" id="q"></div>
      <div class="hint" id="hint"></div>
    </div>
    <div class="warns" id="warns" hidden></div>
    <div class="card" id="ctxCard">
      <h3>Where the value is</h3>
      <div id="sec"></div>
      <div class="ctx" id="ctx"></div>
    </div>
    <div class="card" id="candCard">
      <h3>Other options in this PDF <span style="text-transform:none;letter-spacing:0">(click to see them on the page)</span></h3>
      <div id="cands"></div>
    </div>
    <div class="card" id="ansCard">
      <div class="answers">
        <button class="ans yes" data-a="yes">&#10003; Correct<small>key Y</small></button>
        <button class="ans no" data-a="no">&#10007; Wrong<small>key N</small></button>
        <button class="ans unsure" data-a="unsure">? Unsure<small>key U</small></button>
      </div>
      <div class="fix" id="fix">
        <label for="fixVal">The correct value (format: <span id="fmt"></span>, or NOT_STATED / NOT_APPLICABLE)</label>
        <div class="row"><input type="text" id="fixVal" autocomplete="off"><button class="save" id="fixSave">Save</button></div>
      </div>
      <div class="note">
        <label for="note">Note (optional, e.g. why you are unsure)</label>
        <input type="text" id="note" autocomplete="off">
      </div>
      <div class="saved" id="saved"></div>
      <div class="keys"><kbd>Y</kbd> correct &nbsp;<kbd>N</kbd> wrong &nbsp;<kbd>U</kbd> unsure &nbsp;<kbd>&larr;</kbd><kbd>&rarr;</kbd> labels &nbsp;<kbd>[</kbd><kbd>]</kbd> pages</div>
    </div>
  </section>
</main>
<div id="modal"><div class="card"><h3>Write answers to labels.xlsx</h3><pre id="modalText"></pre>
<button class="ghost" id="modalClose">Close</button></div></div>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let S = {items: [], cur: 0, item: null, page: 1, n: 1, zoom: 1, hl: null, pw: 1};

async function api(path, body) {
  const r = await fetch(path, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {});
  const j = await r.json();
  if (j.error) { alert("Problem: " + j.error); throw new Error(j.error); }
  return j;
}
function mark(a) { return a === "yes" ? "✓" : a === "no" ? "✗" : a === "unsure" ? "?" : "  "; }
function renderState(st) {
  S.items = st.items;
  const c = st.counts, t = st.total, done = c.yes + c.no + c.unsure;
  $("counts").textContent = `${done} of ${t} answered  ·  ${c.yes} correct  ·  ${c.no} wrong  ·  ${c.unsure} unsure`;
  $("bOk").style.width = (100 * c.yes / t) + "%"; $("bNo").style.width = (100 * c.no / t) + "%"; $("bUn").style.width = (100 * c.unsure / t) + "%";
  const sel = $("list"); const keep = S.cur;
  sel.innerHTML = st.items.map(x => `<option value="${x.i}">${mark(x.answer)}  ${x.id} · ${esc(x.nice)} · ${esc(x.value)}</option>`).join("");
  sel.value = keep;
}
function nextOpen(from) {
  const n = S.items.length;
  for (let k = 1; k <= n; k++) { const j = (from + k) % n; if (!S.items[j].answer) return j; }
  return null;
}
async function load(i) {
  S.cur = i; $("list").value = i;
  const d = await api(`/api/item?i=${i}`);
  S.item = d;
  $("file").innerHTML = `<b>${esc(d.id)}</b> · target part <b>${esc(d.target)}</b> · ${d.n_pages} pages · label ${d.i + 1} of ${d.total}`;
  $("attr").textContent = d.nice;
  $("value").textContent = d.value;
  $("also").textContent = d.also ? "Also accepted: " + d.also : "";
  $("q").textContent = d.question; $("hint").textContent = d.hint; $("fmt").textContent = d.format;
  const w = d.warnings.slice(); if (d.image_page && !w.some(x => x.includes("image"))) w.push("This page is an image: look at the page on the left.");
  $("warns").hidden = !w.length;
  $("warns").innerHTML = w.length ? `<b>Look closely</b><ul>${w.map(x => `<li>${esc(x.replace(/^- /, ""))}</li>`).join("")}</ul>` : "";
  const c = d.context;
  if (d.label_span) {
    $("sec").innerHTML = (c.section ? `<span class="tag ${c.section.replace(/ /g, "-")}">${esc(c.section)}</span>` : "") + `<span class="file">page ${d.found_page}</span>`;
    $("ctx").innerHTML = `${esc(c.before)} <mark>${esc(c.match)}</mark> ${esc(c.after)}`;
  } else {
    $("sec").innerHTML = "";
    $("ctx").innerHTML = d.empty ? "The label says the PDF does not give this. Check the options below."
      : d.attribute === "component_name" ? "A name is a description, so it is not matched word for word. Compare it with the title of the datasheet on the left."
      : `<span class="err">The value was not found in the PDF text.</span> ${d.image_page ? "The page is an image: look at it on the left." : "Look at the page on the left."}`;
  }
  $("cands").innerHTML = d.cands.length ? d.cands.map((x, k) => {
    const tags = [x.tag, x.section].filter(Boolean).map(t => `<span class="tag ${t.replace(/ /g, "-")}">${esc(t)}</span>`).join("");
    const cls = "cand" + (x.is_label ? " here" : "") + (x.page ? "" : " static");
    return `<button class="${cls}" data-k="${k}">${x.page && x.span ? `<span class="p">p${x.page}</span>` : ""}${tags}${esc(x.text)}${x.is_label ? "  <b>← the label</b>" : ""}</button>`;
  }).join("") : `<div class="file">No other options found.</div>`;
  document.querySelectorAll("#cands .cand").forEach(b => b.onclick = () => {
    const x = d.cands[+b.dataset.k]; if (!x.page) return;
    show(x.page, x.span ? {s: x.span[0], e: x.span[1], cls: "cand"} : {find: x.find, cls: "cand"});
  });
  const a = d.answer || {};
  document.querySelectorAll(".ans").forEach(b => b.classList.toggle("on", b.dataset.a === a.answer));
  $("fix").classList.toggle("show", a.answer === "no");
  $("fixVal").value = a.value || ""; $("note").value = a.note || "";
  $("saved").textContent = a.answer ? "Saved: " + ({yes: "correct", no: "wrong → " + (a.value || "?"), unsure: "unsure"}[a.answer]) : "";
  $("openPdf").href = `/pdf/${d.id}#page=${d.found_page || d.page || 1}`;
  toLabel();
}
function toLabel() {
  const d = S.item;
  const p = d.found_page || d.page || 1;
  show(p, d.label_span ? {s: d.label_span[0], e: d.label_span[1], cls: ""} : null);
}
async function show(p, hl) {
  const d = S.item; S.page = p; S.hl = hl;
  const info = await api(`/api/pageinfo?id=${d.id}&p=${p}`);
  S.n = info.n; S.pw = info.w; S.ph = info.h;
  $("pgLabel").textContent = `page ${p} of ${info.n}`;
  const img = $("img");
  sizeWrap();
  await new Promise(res => { img.onload = res; img.onerror = res; img.src = `/api/page?id=${d.id}&p=${p}`; });
  if (S.page !== p || S.item !== d) return;  // the user moved on while the page was loading
  let boxes = [];
  if (hl) boxes = await api(`/api/boxes?id=${d.id}&p=${p}` + (hl.find !== undefined ? `&find=${encodeURIComponent(hl.find || "")}` : `&s=${hl.s}&e=${hl.e}`));
  draw(boxes, hl ? hl.cls : "");
  const note = document.querySelector(".imgnote"); if (note) note.remove();
  if (d.image_page && p === d.page) { const n = document.createElement("div"); n.className = "imgnote"; n.textContent = "Image page: no text to highlight"; $("wrap").appendChild(n); }
}
function sizeWrap() {
  const avail = $("scroll").clientWidth - 36;
  $("wrap").style.width = Math.round(avail * S.zoom) + "px";
}
function draw(boxes, cls) {
  document.querySelectorAll("#wrap .box").forEach(b => b.remove());
  const W = $("wrap").clientWidth, k = W / S.pw;
  let first = null;
  for (const b of boxes) {
    const el = document.createElement("div");
    el.className = "box " + cls;
    el.style.left = (b[0] * k - 3) + "px"; el.style.top = (b[1] * k - 3) + "px";
    el.style.width = ((b[2] - b[0]) * k + 6) + "px"; el.style.height = ((b[3] - b[1]) * k + 6) + "px";
    $("wrap").appendChild(el); if (!first) first = el;
  }
  S.boxes = boxes; S.boxCls = cls;
  const sc = $("scroll");
  if (first) sc.scrollTo({top: Math.max(0, parseFloat(first.style.top) - sc.clientHeight / 3), left: Math.max(0, parseFloat(first.style.left) - sc.clientWidth / 3), behavior: "smooth"});
  else sc.scrollTo({top: 0});
}
async function answer(a) {
  const d = S.item;
  if (a === "no") {
    $("fix").classList.add("show");
    document.querySelectorAll(".ans").forEach(b => b.classList.toggle("on", b.dataset.a === "no"));
    $("fixVal").focus();
    if (!$("fixVal").value.trim()) { $("saved").textContent = "Type the correct value, then press Enter."; return; }
  }
  const st = await api("/api/answer", {i: d.i, answer: a, value: a === "no" ? $("fixVal").value : null, note: $("note").value});
  renderState(st);
  document.querySelectorAll(".ans").forEach(b => b.classList.toggle("on", b.dataset.a === a));
  $("saved").textContent = "Saved.";
  const j = nextOpen(S.cur);
  setTimeout(() => { if (j !== null) load(j); else $("saved").textContent = "All labels answered. Click 'Write answers to labels.xlsx'."; }, 250);
}
document.querySelectorAll(".ans").forEach(b => b.onclick = () => answer(b.dataset.a));
$("fixSave").onclick = () => answer("no");
$("fixVal").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); answer("no"); } });
$("note").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); const a = (S.item.answer || {}).answer; if (a) answer(a); } });
$("prev").onclick = () => load((S.cur - 1 + S.items.length) % S.items.length);
$("next").onclick = () => load((S.cur + 1) % S.items.length);
$("list").onchange = e => load(+e.target.value);
$("nextOpen").onclick = () => { const j = nextOpen(S.cur); if (j !== null) load(j); };
$("pPrev").onclick = () => S.page > 1 && show(S.page - 1, null);
$("pNext").onclick = () => S.page < S.n && show(S.page + 1, null);
$("zIn").onclick = () => { S.zoom = Math.min(3, S.zoom + 0.25); sizeWrap(); draw(S.boxes || [], S.boxCls); };
$("zOut").onclick = () => { S.zoom = Math.max(0.5, S.zoom - 0.25); sizeWrap(); draw(S.boxes || [], S.boxCls); };
$("toLabel").onclick = toLabel;
window.addEventListener("resize", () => { sizeWrap(); draw(S.boxes || [], S.boxCls); });
$("apply").onclick = async () => {
  $("modalText").textContent = "Working..."; $("modal").classList.add("show");
  const r = await api("/api/apply", {}); $("modalText").textContent = r.text;
};
$("modalClose").onclick = () => $("modal").classList.remove("show");
document.addEventListener("keydown", e => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT" || e.ctrlKey || e.altKey || e.metaKey) return;
  const k = e.key.toLowerCase();
  if (k === "y") answer("yes"); else if (k === "n") answer("no"); else if (k === "u") answer("unsure");
  else if (e.key === "ArrowRight") $("next").click(); else if (e.key === "ArrowLeft") $("prev").click();
  else if (e.key === "]") $("pNext").click(); else if (e.key === "[") $("pPrev").click();
  else return;
  e.preventDefault();
});
(async () => {
  const st = await api("/api/state"); renderState(st);
  const j = st.items.findIndex(x => !x.answer);
  load(j >= 0 ? j : 0);
})();
</script>
</body></html>
"""

if __name__ == "__main__":
    main()

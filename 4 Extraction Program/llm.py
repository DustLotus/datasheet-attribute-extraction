"""Shared code for approach B (text + LLM) and approach C (page images + the same LLM).

B and C use the same model, the same prompt, the same output format and the same selected pages. The only
difference is the input: B gets the text of the pages (from loader.py), C gets images of the same pages.
So B against C is a clean test of text input against image input.

    approach_b.py / approach_c.py   thin wrappers that call run()
    py -3 llm.py --models           list the Gemini models the API key can use
    py -3 llm.py --pages --split dev   show which pages are selected, and how many label pages they contain

Settings that must stay fixed once tuning starts are at the top (MODEL, MAX_PAGES, IMAGE_DPI, PROMPT_VERSION).
The API key is read from GEMINI_API_KEY in '3 Data and Labelling/.env'. Every answer is cached in cache/llm,
so a rerun with the same settings costs nothing and gives the same result.

Privacy: only the public datasheets in labelling_set/pdfs and the two Bojay drawings may be sent. Bojay gave
general permission in November 2026 to use the files it provided in this project. Any other file from Bojay is
still refused. The web page (web_app.py) saves uploaded files in uploads/ and may send them,
after the user confirms the file is a public datasheet; a file identical to any other Bojay file is refused.
"""
import argparse, csv, hashlib, json, os, re, sys, time
from pathlib import Path

import loader
from common import ATTRS, Answer, NOT_STATED, RUNS, ids_for_split, log_run, targets, write_predictions

HERE = Path(__file__).resolve().parent
ENV_DIR = HERE.parent / "3 Data and Labelling"
BOJAY = ENV_DIR / "Bojay Data (not public, do not upload)"
BOJAY_ALLOWED = {"CXXX datasheet.pdf", "DDR504112002C_SPEC.pdf"}   # case study, report 6.4
LLM_CACHE = HERE / "cache" / "llm"
UPLOADS = HERE / "uploads"  # files uploaded in the web page (web_app.py); kept on this computer only

MODEL = "gemini-3.8-flash"  # pinned 30 Nov 2026: the newest Flash model listed by --models, not a preview
PRICES = {                  # model -> (USD per 1M input tokens, USD per 1M output tokens incl. thinking)
    "gemini-3.8-flash": (0.75, 3.75),   # paid tier, through 31 Dec 2026; from 1 Jan 2027 it is 1.50 / 7.50
}
MAX_PAGES = 8               # pages sent per datasheet (the same pages for B and C)
IMAGE_DPI = 110             # page image resolution for C
TEMPERATURE = 0.0
PROMPT_VERSION = 2          # bump when the prompt changes, so cached answers are not reused (v2: keep the pin count in package names)

NOT_APPLICABLE = "NOT_APPLICABLE"

PROMPT = """You extract six attributes of ONE electronic component from its datasheet.
You get the target part number and some pages of the datasheet ({input_kind}). Datasheets often cover a whole
family of parts: give the answer for the target part only, never for another grade, package or variant.

Use only what the datasheet pages show. Do not use your own knowledge or guess.
Each answer is one of:
- a value, written as described below;
- NOT_STATED: the attribute makes sense for this part, but the pages do not give it;
- NOT_APPLICABLE: the attribute has no meaning for this type of part.

Attributes:
1. component_name: a short noun phrase from the title saying what the part is, without series, brand or
   marketing words (for example "Low-dropout voltage regulator", "N-channel MOSFET"). Not the part number.
2. part_number: the most exact part number printed in the pages that identifies the target part, exactly as
   printed (capitals and punctuation kept). If the full target number is not printed as a whole, give the
   most exact printed form of it (often the base number). Never build a number that is not printed, and never
   give a different part's number.
3. voltage: the main voltage for this type of part.
   - ICs, modules, sensors, displays: the supply or input voltage (VCC, VDD, VIN) from the recommended
     operating conditions. If there are several supplies, the first one in that table. Fixed-output
     regulators: the input voltage, not the output voltage.
   - Diodes: maximum reverse voltage (VR or VRRM). MOSFETs: VDSS. Bipolar transistors: VCEO.
   - Optocouplers: isolation voltage. LEDs: typical forward voltage (VF).
   - Capacitors, fuses, connectors, resistors: rated or working voltage, else NOT_STATED.
   - Inductors, crystals, battery holders: NOT_APPLICABLE unless a rated voltage is given.
   - Batteries and motors: nominal or rated voltage. Relays: coil voltage. Switches: contact rating.
   - Off-line power ICs: the AC input range (for example 85 to 265 VAC).
   If a min and max are given, give the range. Use a typical value only when no range is given. Never use an
   absolute maximum rating when a recommended range exists; if only an absolute maximum exists, use it.
   Format: "1.7 to 3.6 V" for a range, "25 V" for one value, "250 VAC" for AC. Convert kV to V.
4. pin_count: the number of electrical pins, leads, balls or pads of the target part's package, as a whole
   number (for example "64"). Count unused (NC) pins. Do not count a thermal pad unless it has a pin number.
   Connectors: the number of positions. Modules: pins or pads if stated or countable, else NOT_STATED.
   Two-terminal resistors, capacitors, inductors, crystals, fuses, batteries, motors: NOT_APPLICABLE.
   Switches and battery holders: the number of terminals if stated, else NOT_STATED.
5. package_type: the standard name of the target part's package or case, as printed (for example "LQFP64",
   "TSOP-5"). Keep the pin count that the datasheet gives with the package: "16-pin narrow SOIC" is
   "SOIC-16" (or "16-pin narrow SOIC"), never just "SOIC" or "narrow SOIC". Chip components: the EIA size code (for example "0402"), else the maker's own size code, else
   NOT_STATED. Modules: the form factor or mounting named (LGA, castellated), else NOT_STATED. Packing (tape,
   reel, tray, quantity), lead style and dimensions are not package names. Connectors, motors, batteries,
   displays, switches, battery holders: NOT_APPLICABLE.
6. temperature_range: the operating temperature range of the target part, as "-40 to 85 °C". Prefer the
   ambient range (TA), then a general operating range, then case, then junction (TJ). Use the grade that the
   target part number selects. If only a maximum is given, write "max 175 °C". Never use a storage
   temperature, a test condition or the axis of a graph.

For every attribute also give the page number the answer comes from (0 if there is no value) and the
evidence: the few words of the page that the answer is based on (empty if there is no value).
Answer only with the JSON object."""

USER = "Target part number: {target}\n\n{pages_note}"

SCHEMA = {
    "type": "object",
    "properties": {a: {"type": "object",
                       "properties": {"value": {"type": "string"}, "page": {"type": "integer"},
                                      "evidence": {"type": "string"}},
                       "required": ["value", "page", "evidence"]} for a in ATTRS},
    "required": ATTRS,
}


# ---------------- page selection (shared by B and C) ----------------
KEYWORDS = [  # (pattern, weight): pages with the information the six attributes need
    (r"order(?:ing)?\s*(?:information|code|guide|number)|orderable|part\s*number(?:ing)?\s*(?:system|guide)?|"
     r"product\s*(?:list|model)|device\s*information", 4),
    (r"recommended\s*operating|operating\s*conditions", 4),
    (r"pin\s*(?:configuration|assignment|description|function|out)|pinout|terminal\s*(?:functions|configuration)", 3),
    (r"absolute\s*maximum|maximum\s*ratings", 2),
    (r"electrical\s*(?:and\s*optical\s*)?characteristics|specifications|ratings", 2),
    (r"operating\s*(?:ambient\s*|junction\s*)?temperature|temperature\s*range", 2),
    (r"package\s*(?:information|outline|dimensions|type)|case\s*size|mechanical\s*data", 1),
    (r"features|description", 1),
]


def compact(s):
    return re.sub(r"[^A-Z0-9]", "", str(s).upper())


def select_pages(doc, target, max_pages=MAX_PAGES):
    """The page numbers sent to the model, in page order. Page 1 always; then the pages that name the target
    part or have ordering, operating-condition, pin and rating tables. Image pages have no text to search, so in
    files with no usable text the first pages are taken."""
    if len(doc.pages) <= max_pages:
        return [p.number for p in doc.pages if p.kind != "blank"] or [1]
    t_full = compact(target)
    t_base = t_full[:max(5, int(len(t_full) * 0.7))]
    scored = []
    for p in doc.pages:
        if p.kind == "blank":
            continue
        txt = p.text.lower()
        s = 100 if p.number == 1 else 0
        c = compact(p.text)
        s += 6 if t_full and t_full in c else (2 if t_base and t_base in c else 0)
        s += sum(w for pat, w in KEYWORDS if re.search(pat, txt))
        if p.kind in ("image", "drawing") and not p.text.strip():
            s += 1                      # no text to judge it by; a little ahead of empty-scoring text pages
        scored.append((-s, p.number))
    return sorted(n for _, n in sorted(scored)[:max_pages])


# ---------------- model call ----------------
def load_env():
    for name in (".env", ".env.txt"):
        f = ENV_DIR / name
        if f.exists():
            for line in f.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if v.strip().strip("\"'"):
                        os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def client():
    load_env()
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        sys.exit("No GEMINI_API_KEY found. Add the line GEMINI_API_KEY=... to '3 Data and Labelling/.env'.")
    from google import genai
    return genai.Client(api_key=key)


def guard(doc):
    p = Path(doc.path).resolve()
    if p.parent == UPLOADS.resolve():
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        for f in BOJAY.glob("*"):
            if f.is_file() and f.name not in BOJAY_ALLOWED and hashlib.sha256(f.read_bytes()).hexdigest() == h:
                sys.exit("Refused: this file is one of Bojay's files that may not be sent to a cloud model.")
        return
    if "bojay" in str(p).lower():
        if p.parent == BOJAY.resolve() and p.name in BOJAY_ALLOWED:
            return
        sys.exit("Refused: only the two Bojay drawings that Bojay agreed to (30 Nov 2026) may be sent to a cloud model.")
    if p.parent != loader.PDFS.resolve():
        sys.exit(f"Refused: only the public datasheets in {loader.PDFS} may be sent to the model.")


def build_contents(doc, target, pages, mode):
    """mode 'text' (approach B) or 'image' (approach C)."""
    from google.genai import types
    if mode == "text":
        body = doc.text(pages=pages)
        note = f"Pages {', '.join(map(str, pages))} of the datasheet (text extracted from the PDF):\n\n{body}"
        return [USER.format(target=target, pages_note=note)], len(body)
    parts = [USER.format(target=target, pages_note=f"Pages {', '.join(map(str, pages))} of the datasheet "
                                                     f"(images follow, each after its page number):")]
    for n in pages:
        parts += [f"=== Page {n} ===", types.Part.from_bytes(data=doc.image(n, dpi=IMAGE_DPI), mime_type="image/png")]
    return parts, 0


def cache_key(doc, target, pages, mode, model):
    h = hashlib.sha256()
    h.update(json.dumps([model, PROMPT_VERSION, MAX_PAGES, IMAGE_DPI, TEMPERATURE, mode, target, pages]).encode())
    h.update(Path(doc.path).read_bytes())
    return LLM_CACHE / f"{doc.id}_{mode}_{h.hexdigest()[:16]}.json"


def parse(text):
    """The model's JSON -> {attr: Answer}. Raises ValueError if it is not usable."""
    data = json.loads(text)
    out = {}
    for a in ATTRS:
        d = data[a]
        v = str(d.get("value") or "").strip()
        up = v.upper().replace(" ", "_")
        if up in ("NOT_STATED", "NOT_APPLICABLE", "N/A", "NA", "NONE", ""):
            v = NOT_APPLICABLE if up in ("NOT_APPLICABLE", "N/A", "NA") else NOT_STATED
        page = d.get("page") or None
        out[a] = Answer(v, int(page) if page else None, str(d.get("evidence") or "")[:300])
    return out


def cost_of(usage, model):
    if model not in PRICES or not usage:
        return 0.0
    pin, pout = PRICES[model]
    out_tokens = (usage.get("candidates_token_count") or 0) + (usage.get("thoughts_token_count") or 0)
    return round((usage.get("prompt_token_count") or 0) * pin / 1e6 + out_tokens * pout / 1e6, 6)


def ask(doc, target, mode, model=MODEL, dry_run=False):
    """Answers for one datasheet. Returns ({attr: Answer}, seconds, cost_usd, info)."""
    guard(doc)
    pages = select_pages(doc, target)
    cf = cache_key(doc, target, pages, mode, model)
    if dry_run:
        _, chars = build_contents(doc, target, pages, "text") if mode == "text" else (None, 0)
        return {}, 0.0, 0.0, {"pages": pages, "chars": chars, "cached": cf.exists()}
    if cf.exists():
        c = json.loads(cf.read_text(encoding="utf-8"))
        return parse(c["response"]), c["seconds"], c["cost_usd"], {"pages": pages, "cached": True}
    from google.genai import types
    cl = client()
    contents, _ = build_contents(doc, target, pages, mode)
    config = types.GenerateContentConfig(
        system_instruction=PROMPT.format(input_kind="as extracted text" if mode == "text" else "as page images"),
        temperature=TEMPERATURE, response_mime_type="application/json", response_json_schema=SCHEMA)
    t0, last_err, invalid = time.perf_counter(), None, 0
    for attempt in range(4):
        try:
            r = cl.models.generate_content(model=model, contents=contents, config=config)
            answers = parse(r.text)
            break
        except (ValueError, KeyError, TypeError) as e:     # invalid output: retry once (method, section 4.4)
            last_err, invalid = e, invalid + 1
            if invalid > 1:
                raise RuntimeError(f"{doc.id}: invalid answer twice: {e}")
        except Exception as e:                              # rate limit or server error: wait and retry
            last_err = e
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
    secs = time.perf_counter() - t0 + doc.seconds
    usage = r.usage_metadata.model_dump() if r.usage_metadata else {}
    cost = cost_of(usage, model)
    LLM_CACHE.mkdir(parents=True, exist_ok=True)
    cf.write_text(json.dumps({"id": doc.id, "model": model, "mode": mode, "pages": pages, "prompt_version":
                              PROMPT_VERSION, "seconds": round(secs, 3), "cost_usd": cost, "usage": usage,
                              "invalid_retries": invalid, "response": r.text}, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    return answers, secs, cost, {"pages": pages, "cached": False}


# ---------------- running and scoring ----------------
def run(approach, mode, version, argv=None):
    ap = argparse.ArgumentParser(description=f"Approach {approach} ({mode} + LLM)")
    ap.add_argument("target", nargs="?", help="one file ID, for example L06")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--dry-run", action="store_true", help="no API call: show the selected pages and the size")
    ap.add_argument("--phase-6", action="store_true", help="needed to run on the test set (time plan phase 6)")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    if MODEL == "SET-ME" and not a.dry_run:
        sys.exit("The model is not chosen yet: set MODEL in llm.py (see py -3 llm.py --models).")
    tg = targets()
    if a.target:
        ans, secs, cost, info = ask(loader.load(a.target), tg.get(a.target, ""), mode, dry_run=a.dry_run)
        print(f"pages sent: {info['pages']}" + (" (cached)" if info.get("cached") else ""))
        for k in ATTRS:
            if k in ans:
                x = ans[k]
                print(f"{k:18} {x.value!s:40} p{x.page}  <- {x.evidence[:80]}")
        print(f"{secs:.1f} s, {cost:.4f} USD" if ans else f"{info.get('chars', 0):,} characters of text")
        return
    if not a.split:
        ap.error("give a file ID or --split")
    if a.split == "test" and not a.phase_6:
        sys.exit("The test set is only used once, after tuning (time plan phase 6). Add --phase-6 to confirm.")
    results, total = [], 0.0
    for i in ids_for_split(a.split):
        ans, secs, cost, info = ask(loader.load(i), tg[i], mode, dry_run=a.dry_run)
        total += cost
        if a.dry_run:
            print(f"{i}: pages {info['pages']}" + (f", {info['chars']:,} chars" if mode == "text" else "")
                  + (" (answer cached)" if info["cached"] else ""))
        else:
            print(f"{i}: pages {info['pages']}" + (" (cached)" if info["cached"] else f", {secs:.1f} s, {cost:.4f} USD"))
        results.append((i, ans, secs, cost))
    if a.dry_run:
        return
    out = write_predictions(RUNS / f"approach_{approach.lower()}_{version}_{a.split}.jsonl", approach, results)
    import score
    labels = score.load_labels(a.split)
    preds, meta = score.load_predictions(out)
    c, detail = score.score(labels, preds)
    s = score.report(c, meta)
    s["name_f1"] = score.prf(c["component_name"])[2]
    s["seconds"] = sum(r[2] for r in results) / len(results)
    s["cost"] = total / len(results)
    with open(RUNS / f"approach_{approach.lower()}_{version}_{a.split}_details.csv", "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0])); w.writeheader(); w.writerows(detail)
    log_run(approach, version, a.split, out, s, (a.note + f" | model {MODEL}").strip(" |"))
    print("written", out, f"total cost {total:.4f} USD")


def page_report(split):
    """How many label pages the selection contains (dev only, so the test set does not shape the selection)."""
    import score
    labels = score.load_labels(split)
    tg, hit, tot, rows = targets(), 0, 0, []
    for i in ids_for_split(split):
        doc = loader.load(i)
        sel = select_pages(doc, tg[i])
        need = sorted({int(v["page"]) for (lid, _), v in labels.items() if lid == i and v.get("page")})
        got = [p for p in need if p in sel]
        hit, tot = hit + len(got), tot + len(need)
        miss = [p for p in need if p not in sel]
        print(f"{i}: {len(doc.pages):3} pages, sent {sel}, label pages {need}" + (f"  MISSING {miss}" if miss else ""))
    print(f"label pages included: {hit}/{tot} = {hit / max(tot, 1):.0%}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--models", action="store_true", help="list the Gemini models this key can use")
    ap.add_argument("--pages", action="store_true", help="check the page selection against the label pages")
    ap.add_argument("--split", choices=["dev"], default="dev")
    a = ap.parse_args()
    if a.models:
        cl = client()                     # keep a reference: the list loads lazily through this client
        for m in cl.models.list():
            if "generateContent" in (m.supported_actions or []) and "flash" in m.name:
                print(f"{m.name:45} {m.display_name or '':35} in {m.input_token_limit}")
    elif a.pages:
        page_report(a.split)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()

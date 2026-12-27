"""Web page for the datasheet extractor (report section 5.4).

    double-click 'Start web page.bat'      or      py -3 -m streamlit run web_app.py

Two ways to use it:
  1. Upload a new PDF and type the part number. Approach C (page images + Gemini, recommended in section 7.2)
     or approach A (text + rules, offline: nothing leaves this computer) reads it.
  2. Pick one of the 50 labelled datasheets. The page shows the saved answers of the scored runs (A5, B2, C2)
     next to the labels. Nothing is run again, so the test set is not touched and no API call is made.

The six values can be saved as CSV or JSON (the same layout as the prediction files). Uploaded files are kept
in uploads/ on this computer only. The page answers on this computer only (server address localhost).
"""
import csv, datetime, hashlib, io, json

import pandas as pd
import pymupdf
import streamlit as st

import approach_a, llm, loader, score
from common import ATTRS, NOT_STATED, RUNS, SPLIT_CSV

NAMES = {"component_name": "Component name", "part_number": "Part number", "voltage": "Voltage",
         "pin_count": "Pin count", "package_type": "Package type", "temperature_range": "Temperature range"}
SHOWN = {NOT_STATED: "not stated", llm.NOT_APPLICABLE: "not applicable"}
UPLOAD_APPROACHES = {"C": "C: page images + Gemini (recommended)", "A": "A: text + rules (offline)"}
SAVED_APPROACHES = {"A": "A: text + rules", "B": "B: text + Gemini", "C": "C: page images + Gemini"}
SAVED_RUNS = {"A": "approach_a_A5_{split}.jsonl", "B": "approach_b_B2_{split}.jsonl", "C": "approach_c_C2_{split}.jsonl"}
HIGHLIGHT = (0.92, 0.41, 0.20)          # approach B/C orange from the report figures


# ---------------- data ----------------
@st.cache_data
def labelled_files():
    with open(SPLIT_CSV, encoding="utf-8-sig") as f:
        return {r["id"]: r for r in csv.DictReader(f)}


@st.cache_data
def labels(split):
    return score.load_labels(split)


@st.cache_data
def saved_answers(approach, split):
    out = {}
    for line in (RUNS / SAVED_RUNS[approach].format(split=split)).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            out[rec["id"]] = rec
    return out


def as_dict(answers):
    """{attr: Answer} or {attr: dict} -> {attr: {value, page, evidence}}"""
    out = {}
    for a in ATTRS:
        x = answers.get(a)
        if x is None:
            out[a] = {"value": NOT_STATED, "page": None, "evidence": ""}
        elif isinstance(x, dict):
            out[a] = {"value": x.get("value") or NOT_STATED, "page": x.get("page"), "evidence": x.get("evidence") or ""}
        else:
            out[a] = {"value": x.value or NOT_STATED, "page": x.page, "evidence": x.evidence or ""}
    return out


# ---------------- running ----------------
def save_upload(data):
    llm.UPLOADS.mkdir(exist_ok=True)
    p = llm.UPLOADS / f"upload_{hashlib.sha256(data).hexdigest()[:12]}.pdf"
    if not p.exists():
        p.write_bytes(data)
    return p


def run_upload(path, target, approach):
    """Runs approach A or C on an uploaded file. Returns the result dict that show_result() displays."""
    doc = loader.load(str(path))
    if approach == "A":
        ans, secs = approach_a.extract(str(path), target)
        cost, pages, cached = 0.0, None, False
    else:
        ans, secs, cost, info = llm.ask(doc, target, "image")
        pages, cached = info["pages"], info["cached"]
    return {"path": str(path), "target": target, "approach": approach, "answers": as_dict(ans),
            "seconds": secs, "cost": cost, "pages_sent": pages, "cached": cached, "n_pages": len(doc.pages)}


def saved_result(doc_id, approach):
    """The saved answer of the scored run for one labelled file. Nothing is run again."""
    row = labelled_files()[doc_id]
    rec = saved_answers(approach, row["split"]).get(doc_id)
    doc = loader.load(doc_id)
    lab = labels(row["split"])
    return {"id": doc_id, "path": doc.path, "target": row["part_number"], "approach": approach,
            "answers": as_dict(rec["attributes"]), "seconds": rec["seconds"], "cost": rec["cost_usd"],
            "pages_sent": llm.select_pages(doc, row["part_number"]) if approach in "BC" else None,
            "cached": True, "n_pages": len(doc.pages), "split": row["split"],
            "labels": {a: lab.get((doc_id, a), {}) for a in ATTRS}}


# ---------------- output ----------------
def table_rows(res):
    if "labels" in res:                       # the scorer itself decides the outcome, so it matches Chapter 6
        _, detail = score.score({(res["id"], a): res["labels"][a] for a in ATTRS if res["labels"][a]},
                                {(res["id"], a): res["answers"][a]["value"] for a in ATTRS})
        scored = {d["attribute"]: d for d in detail}
    rows = []
    for a in ATTRS:
        x = res["answers"][a]
        r = {"Attribute": NAMES[a], "Value": SHOWN.get(x["value"], x["value"]),
             "Page": str(x["page"] or ""), "Evidence (words on the page)": " ".join(x["evidence"].split())}
        if "labels" in res:
            d = scored.get(a, {"label": "", "outcome": "no label"})
            r["Label"] = SHOWN.get(d["label"] or NOT_STATED, d["label"] or NOT_STATED)
            r["Outcome"] = d["outcome"]
        rows.append(r)
    return rows


def as_json(res, file_name):
    return json.dumps({"file": file_name, "target": res["target"], "approach": res["approach"],
                       "date": datetime.date.today().isoformat(), "attributes": res["answers"]},
                      ensure_ascii=False, indent=1)


def as_csv(res, file_name):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["file", "target", "approach", "attribute", "value", "page", "evidence"])
    for a in ATTRS:
        x = res["answers"][a]
        w.writerow([file_name, res["target"], res["approach"], a, x["value"], x["page"] or "",
                    " ".join(x["evidence"].split())])
    return buf.getvalue().encode("utf-8-sig")


def page_image(path, number, boxes):
    """PNG of one page with a box around the words each answer is based on (the file itself is not changed)."""
    pdf = pymupdf.open(path)
    page = pdf[number - 1]
    for a in list(page.annots()):
        page.delete_annot(a)
    for text in boxes:
        for r in page.search_for(text)[:3]:
            annot = page.add_rect_annot(r + (-2, -2, 2, 2))
            annot.set_colors(stroke=HIGHLIGHT)
            annot.set_border(width=1.5)
            annot.update()
    return page.get_pixmap(dpi=110).tobytes("png")


def show_result(res, file_name):
    st.subheader(f"{file_name}  ·  {res['target']}")
    c1, c2, c3 = st.columns(3)
    c1.metric("Approach", res["approach"])
    c2.metric("Time", f"{res['seconds']:.1f} s")
    c3.metric("Cost", f"{res['cost']:.4f} USD")
    note = f"{res['n_pages']} pages in the file."
    if res["pages_sent"]:
        note += f" Pages sent to the model: {', '.join(map(str, res['pages_sent']))}."
    if res.get("cached") and "labels" not in res:
        note += " This file was read before, so the saved answer is shown: no new API call, no new cost."
    if "labels" in res:
        note += (f" Saved answer from the scored {res['split']} run; the outcome uses the same matching rules as "
                 "the scorer (section 4.7).")
    st.caption(note)
    st.table(pd.DataFrame(table_rows(res)).set_index("Attribute").fillna(""))

    d1, d2, _ = st.columns([1, 1, 3])
    stem = file_name.rsplit(".", 1)[0]
    d1.download_button("Save as CSV", as_csv(res, file_name), f"{stem}_attributes.csv", "text/csv",
                       on_click="ignore", width="stretch")
    d2.download_button("Save as JSON", as_json(res, file_name), f"{stem}_attributes.json", "application/json",
                       on_click="ignore", width="stretch")

    cited = {}
    for a in ATTRS:
        x = res["answers"][a]
        if x["page"] and 1 <= int(x["page"]) <= res["n_pages"]:
            cited.setdefault(int(x["page"]), []).append(a)
    if cited:
        with st.expander("Check the values on the source pages", expanded=False):
            st.caption("Boxes mark the words each value is based on (not possible on image-only pages).")
            for n in sorted(cited):
                boxes = []
                for a in cited[n]:
                    x = res["answers"][a]
                    boxes += [l.strip() for l in x["evidence"].splitlines() if len(l.strip()) >= 3] or [x["value"]]
                st.image(page_image(res["path"], n, boxes), width="stretch",
                         caption=f"Page {n}: {', '.join(NAMES[a].lower() for a in cited[n])}")


# ---------------- page ----------------
st.set_page_config(page_title="Datasheet extractor", layout="wide")
st.title("Datasheet attribute extractor")
st.write("Reads six attributes of one electronic component from its datasheet: component name, part number, "
         "voltage, pin count, package type and operating temperature range.")

tab_new, tab_saved = st.tabs(["Upload a datasheet", "Labelled datasheets (saved results)"])

with tab_new:
    up = st.file_uploader("Datasheet (PDF)", type=["pdf"])
    target = st.text_input("Part number you want the values for",
                           help="A datasheet often covers a whole family of parts. The values are given for "
                                "this part.")
    approach = st.radio("Approach", list(UPLOAD_APPROACHES), format_func=UPLOAD_APPROACHES.get, horizontal=True)
    if approach == "C":
        ok = st.checkbox("This is a public datasheet. Up to 8 of its pages may be sent to Google's Gemini API.")
        st.caption("Do not upload company documents that may not leave the company. Approach A keeps the file "
                   "on this computer.")
    else:
        ok = True
    if st.button("Read the datasheet", type="primary", disabled=not (up and target.strip() and ok)):
        data = up.getvalue()
        try:
            pymupdf.open(stream=data, filetype="pdf")
        except Exception:
            st.error("This file could not be opened as a PDF.")
        else:
            try:
                with st.spinner("Reading the datasheet. Approach C takes about half a minute."):
                    st.session_state["new"] = (run_upload(save_upload(data), target.strip(), approach), up.name)
            except SystemExit as e:              # llm.guard and llm.client stop with a message
                st.session_state.pop("new", None)
                st.error(str(e.code))
            except Exception as e:
                st.session_state.pop("new", None)
                st.error(f"The extraction failed: {e}")
    if "new" in st.session_state:
        show_result(*st.session_state["new"])

with tab_saved:
    st.write("The answers that approaches A, B and C gave in the scored runs, next to the labels. Nothing is "
             "run again.")
    files = labelled_files()
    c1, c2 = st.columns([3, 2])
    doc_id = c1.selectbox("Datasheet", list(files), format_func=lambda i: f"{i} · {files[i]['manufacturer']} "
                          f"{files[i]['part_number']} ({files[i]['split']} set)")
    saved = c2.radio("Approach", list(SAVED_APPROACHES), index=2, format_func=SAVED_APPROACHES.get,
                     horizontal=True, key="saved_approach")
    show_result(saved_result(doc_id, saved), files[doc_id]["file"].split("/")[-1])

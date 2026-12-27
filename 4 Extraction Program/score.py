"""Score extraction results against the labels.

Usage:
    python score.py predictions.jsonl                 score one run
    python score.py predictions.jsonl --split test    only test files (default: all)
    python score.py predictions.jsonl --csv out.csv   also write every comparison to a CSV
    python score.py predictions.jsonl --only-predicted   score only the files in the predictions file
    python score.py --freeze-test "note"              freeze the test labels (later changes are reported)

Predictions file: one JSON object per line, one line per datasheet:
    {"id": "L06", "approach": "A", "seconds": 1.2, "cost_usd": 0.0,
     "attributes": {"part_number": {"value": "STM32G071RBT6", "page": 134},
                    "voltage": {"value": "1.7 to 3.6 V", "page": 12},
                    "pin_count": {"value": "NOT_STATED"}, ...}}
A missing attribute counts as no answer.

How a prediction is scored against the label:
    label is a value,   prediction matches          -> TP
    label is a value,   prediction is another value -> FP and FN (wrong value)
    label is a value,   no answer / NOT_STATED / NA -> FN (missed)
    label NOT_STATED or NOT_APPLICABLE, no value given -> correct abstention (TN)
    label NOT_STATED or NOT_APPLICABLE, a value given  -> FP (invented value)
Precision = TP / (TP + FP), recall = TP / (TP + FN), F1 = harmonic mean.
Labels marked unsure = yes are left out of the main scores and counted separately.
component_name uses a relaxed match (word overlap) and is reported apart from the overall score.
"""
import argparse, csv, json, re, sys
from collections import defaultdict
from pathlib import Path

import openpyxl

HERE = Path(__file__).resolve().parent
LABELS = HERE.parent / "3 Data and Labelling" / "labelling_set" / "labels.xlsx"
ATTRS = ["component_name", "part_number", "voltage", "pin_count", "package_type", "temperature_range"]
MAIN = [a for a in ATTRS if a != "component_name"]
EMPTY = {"NOT_STATED", "NOT_APPLICABLE", ""}


# ---------- normalisation ----------
def clean(s):
    s = str(s or "").strip()
    return s.replace("−", "-").replace("–", "-").replace("~", " to ").replace("±", "+-")


def numbers(s):
    """All numbers in a string, as floats (kV converted to V)."""
    s = clean(s).lower()
    vals = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", s.replace(",", "."))]
    if "kv" in s:
        vals = [v * 1000 for v in vals]
    return vals


def key(attr, v):
    """Comparison key for one value."""
    s = clean(v)
    if s.upper() in EMPTY:
        return s.upper()
    if attr == "pin_count":
        n = numbers(s)
        return str(int(n[0])) if n else s.lower()
    if attr in ("voltage", "temperature_range"):
        ac = "ac" if re.search(r"vac|v ac|vrms|v\s*r\.?m\.?s", s.lower()) else ""
        mx = "max" if s.lower().startswith("max") or s.lower().startswith("up to") else ""
        return mx + ac + "|".join(f"{x:g}" for x in sorted(set(numbers(s))))
    if attr == "package_type":
        # The same package is written in several ways: "8-lead SOT-23" = "SOT-23-8", "64-LQFP" = "LQFP64",
        # "SOP-8 (200 mil)" = "8-SOP (200mil)". Bracketed notes (sizes, maker codes) are left out, and a leading
        # pin count is moved to the end. Added 30 Nov 2026, before any test run; applies to every approach.
        s = re.sub(r"\([^)]*\)", "", s.lower()).strip()
        m = re.match(r"^(\d+)[\s\-]*(?:(?:pins?|leads?|ld|balls?|pads?|lands?)\b)?[\s\-]*([^\d\s].*)$", s)
        if m:
            s = m.group(2) + m.group(1)
        return re.sub(r"[\s\-_.,/#]", "", s)
    if attr == "part_number":
        return re.sub(r"[\s\-_.,/#()]", "", s.lower())
    return re.sub(r"\s+", " ", s.lower())


STOP = {"a", "an", "the", "with", "and", "for", "in", "of", "to", "ic", "device"}


def words(s):
    return {w for w in re.findall(r"[a-z0-9]+", clean(s).lower()) if w not in STOP}


def name_match(pred, answers):
    """Relaxed component-name match: at least half of the label's words appear in the prediction."""
    p = words(pred)
    for a in answers:
        w = words(a)
        if w and len(p & w) / len(w) >= 0.5:
            return True
    return False


def matches(attr, pred, value, also):
    answers = [value] + [x.strip() for x in str(also or "").split(";") if x.strip()]
    if attr == "component_name":
        return name_match(pred, answers)
    k = key(attr, pred)
    return any(k == key(attr, a) for a in answers)


# ---------- loading ----------
def load_labels(split=None):
    ws = openpyxl.load_workbook(LABELS, read_only=True)["labels"]
    rows = ws.iter_rows(values_only=True)
    hdr = next(rows)
    out = {}
    for r in rows:
        d = dict(zip(hdr, r))
        if not d.get("id") or (split and d.get("split") != split):
            continue
        out[(d["id"], d["attribute"])] = d
    if split in ("test", None):
        check_frozen(out)
    return out


# ---------- frozen test set ----------
FROZEN = LABELS.parent / "test_set_frozen.json"
SCORED = ("value", "also_correct", "unsure")   # the columns that change a score


def fingerprint(labels):
    """SHA-256 of the scored columns of the test labels, in a fixed order."""
    import hashlib
    rows = sorted((k[0], k[1], *(str(v.get(c) or "") for c in SCORED)) for k, v in labels.items()
                  if v.get("split") == "test")
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest(), rows


def check_frozen(labels):
    """Warn loudly if the test labels changed after they were frozen."""
    if not FROZEN.exists():
        return
    f = json.loads(FROZEN.read_text(encoding="utf-8"))
    h, rows = fingerprint(labels)
    if rows and h != f["sha256"]:
        old = {tuple(r[:2]): r for r in f["rows"]}
        diff = [f"{r[0]} {r[1]}" for r in rows if old.get(tuple(r[:2])) != list(r)]
        print(f"WARNING: the test labels changed after they were frozen on {f['date']}: "
              f"{', '.join(diff[:8])}{' ...' if len(diff) > 8 else ''}. Record why in the Project Log.", file=sys.stderr)


def freeze(note):
    import datetime
    h, rows = fingerprint(load_labels("test"))
    FROZEN.write_text(json.dumps({"date": datetime.date.today().isoformat(), "note": note, "sha256": h,
                                  "columns": ["id", "attribute", *SCORED], "rows": rows},
                                 ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"froze {len(rows)} test labels, sha256 {h[:16]}..., in {FROZEN.name}")


def load_predictions(path):
    preds, meta = {}, {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        meta[rec["id"]] = rec
        for attr, ans in (rec.get("attributes") or {}).items():
            preds[(rec["id"], attr)] = ans.get("value") if isinstance(ans, dict) else ans
    return preds, meta


# ---------- scoring ----------
def score(labels, preds):
    c = defaultdict(lambda: defaultdict(int))
    detail = []
    for (lid, attr), lab in labels.items():
        value = clean(lab.get("value"))
        pred = preds.get((lid, attr))
        pred_s = clean(pred)
        gave = pred_s.upper() not in EMPTY
        label_empty = value.upper() in EMPTY
        if lab.get("unsure") == "yes":
            outcome = "skipped (unsure label)"
        elif label_empty:
            outcome = "invented" if gave else "correct abstention"
        elif not gave:
            outcome = "missed"
        elif matches(attr, pred_s, value, lab.get("also_correct")):
            outcome = "correct"
        else:
            outcome = "wrong value"
        c[attr][outcome] += 1
        detail.append({"id": lid, "attribute": attr, "label": value, "prediction": pred_s, "outcome": outcome})
    return c, detail


def prf(cnt):
    tp = cnt["correct"]
    fp = cnt["wrong value"] + cnt["invented"]
    fn = cnt["wrong value"] + cnt["missed"]
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f


def report(c, meta):
    print(f"{'attribute':18} {'P':>6} {'R':>6} {'F1':>6}  correct wrong missed invented abstain unsure")
    total = defaultdict(int)
    for a in ATTRS:
        p, r, f = prf(c[a])
        x = c[a]
        print(f"{a:18} {p:6.2f} {r:6.2f} {f:6.2f}  {x['correct']:7} {x['wrong value']:5} {x['missed']:6} "
              f"{x['invented']:8} {x['correct abstention']:7} {x['skipped (unsure label)']:6}")
        if a in MAIN:
            for k, v in x.items():
                total[k] += v
    p, r, f = prf(total)
    print(f"{'OVERALL (no name)':18} {p:6.2f} {r:6.2f} {f:6.2f}")
    # The target part number is an input (decision 28 Nov), so part number is also left out once.
    four = defaultdict(int)
    for a in MAIN:
        if a != "part_number":
            for k, v in c[a].items():
                four[k] += v
    p4, r4, f4 = prf(four)
    print(f"{'OVERALL (4 attrs)':18} {p4:6.2f} {r4:6.2f} {f4:6.2f}   (no name, no part number)")
    secs = [m.get("seconds") for m in meta.values() if m.get("seconds") is not None]
    cost = [m.get("cost_usd") for m in meta.values() if m.get("cost_usd") is not None]
    if secs:
        print(f"seconds per datasheet: {sum(secs) / len(secs):.2f}")
    if cost:
        print(f"cost per datasheet (USD): {sum(cost) / len(cost):.4f}")
    return {"overall_f1": f, "precision": p, "recall": r, "f1_4attrs": f4}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("predictions", nargs="?")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--csv")
    ap.add_argument("--only-predicted", action="store_true",
                    help="score only the files that appear in the predictions file")
    ap.add_argument("--freeze-test", metavar="NOTE",
                    help="save a fingerprint of the test labels; later changes are then reported")
    a = ap.parse_args()
    if a.freeze_test:
        return freeze(a.freeze_test)
    if not a.predictions:
        ap.error("give a predictions file")
    labels = load_labels(a.split)
    preds, meta = load_predictions(a.predictions)
    if a.only_predicted:
        labels = {k: v for k, v in labels.items() if k[0] in meta}
    missing = sorted({lid for lid, _ in labels} - set(meta))
    if missing:
        print(f"warning: no predictions for {len(missing)} files: {', '.join(missing[:10])}", file=sys.stderr)
    c, detail = score(labels, preds)
    report(c, meta)
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(detail[0]))
            w.writeheader(); w.writerows(detail)
        print("details written to", a.csv)


if __name__ == "__main__":
    main()

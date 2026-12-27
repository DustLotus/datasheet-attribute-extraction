"""Write label-check answers into labels.xlsx and count the corrections.

The answers come from the label checker app (labelling_set/check_answers_<split>.json) and, for rows not answered
there, from the Excel check sheet (labelling_set/check_sheet_<split>.xlsx) if it exists.

Usage:
    py -3 apply_checks.py                  apply the test answers
    py -3 apply_checks.py --split dev      apply the development answers
    py -3 apply_checks.py --dry-run        only show what would change

For each answer:
    yes     -> status 'checked'
    no      -> value = the corrected value, the old AI value is kept in ai_value, status 'checked (corrected)'
    unsure  -> unsure = yes, status 'checked (unsure)' (the scorer leaves it out)
labelled_by becomes 'ai_checked'. A note is added to the comment. Labels without an answer are left alone, so the
check can be done in parts. labels.xlsx is backed up to labelling_set/backup_before_apply_checks/ first.
Running it twice does not apply anything twice.
"""
import argparse, json, shutil, sys
from collections import Counter
from pathlib import Path

import openpyxl

HERE = Path(__file__).resolve().parent
SET = HERE / "labelling_set"
LABELS = SET / "labels.xlsx"


class Blocked(Exception):
    pass


def is_open(f):
    return (f.parent / ("~$" + f.name)).exists()


def answers_from_json(split):
    """{(id, attribute): answer dict} from the label checker app."""
    f = SET / f"check_answers_{split}.json"
    if not f.exists():
        return {}
    out = {}
    for key, a in json.loads(f.read_text(encoding="utf-8")).items():
        lid, attr = key.split("|")
        if a.get("answer"):
            out[(lid, attr)] = {"answer": a["answer"], "value": a.get("value"), "note": a.get("note"),
                                "label_value": a.get("label_value")}
    return out


def answers_from_sheet(split):
    """{(id, attribute): answer dict} from the Excel check sheet (only answered rows)."""
    f = SET / f"check_sheet_{split}.xlsx"
    if not f.exists():
        return {}
    ws = openpyxl.load_workbook(f, read_only=True)["check"]
    rows = ws.iter_rows(values_only=True)
    h = next(rows)
    out = {}
    for r in rows:
        d = dict(zip(h, r))
        ans = str(d.get("correct?") or "").strip().lower()
        if ans:
            out[(d["id"], d["attribute"])] = {"answer": ans, "value": d.get("correct value (only if no)"),
                                              "note": d.get("your note"), "label_value": d.get("label value")}
    return out


def collect(split):
    a = answers_from_sheet(split)
    a.update(answers_from_json(split))  # the app's answers win
    return a


def apply(answers, split, dry_run=False, say=print):
    """Write `answers` ({(id, attribute): {answer, value, note, label_value}}) into labels.xlsx."""
    if is_open(LABELS):
        raise Blocked("labels.xlsx is open in Excel. Close it first.")
    wb = openpyxl.load_workbook(LABELS)
    ws = wb["labels"]
    hdr = [c.value for c in ws[1]]
    ci = {x: i for i, x in enumerate(hdr)}
    index = {(r[ci["id"]].value, r[ci["attribute"]].value): r for r in ws.iter_rows(min_row=2)}

    done, per_attr, problems = Counter(), Counter(), []
    for key, d in sorted(answers.items()):
        row = index.get(key)
        if row is None:
            problems.append(f"{key}: not in labels.xlsx")
            continue
        if str(row[ci["status"]].value or "").startswith("checked"):
            done["already applied earlier"] += 1
            continue
        if d.get("label_value") is not None and str(row[ci["value"]].value) != str(d["label_value"]):
            problems.append(f"{key}: the label changed since it was checked "
                            f"({d['label_value']!r} -> {row[ci['value']].value!r}); skipped")
            continue
        ans, note = d["answer"], str(d.get("note") or "").strip()
        if ans == "yes":
            status = "checked"
        elif ans == "no":
            new = str(d.get("value") or "").strip()
            if not new:
                problems.append(f"{key}: answered wrong but no correct value given; skipped")
                continue
            status = "checked (corrected)"
            if not row[ci["ai_value"]].value:
                row[ci["ai_value"]].value = row[ci["value"]].value
            row[ci["value"]].value = new
            also = [x.strip() for x in str(row[ci["also_correct"]].value or "").split(";") if x.strip()]
            row[ci["also_correct"]].value = "; ".join(x for x in also if x.lower() != new.lower()) or None
            if "evidence" in ci:
                row[ci["evidence"]].value = None  # re-run check_labels.py --write
        elif ans == "unsure":
            status = "checked (unsure)"
            row[ci["unsure"]].value = "yes"
        else:
            problems.append(f"{key}: answer {ans!r} is not yes / no / unsure; skipped")
            continue
        row[ci["status"]].value = status
        row[ci["labelled_by"]].value = "ai_checked"
        if note:
            old = str(row[ci["comment"]].value or "").strip()
            row[ci["comment"]].value = (old + ("" if old.endswith(".") else ".") + " " if old else "") + f"Check: {note}"
        done[status] += 1
        per_attr[(key[1], status)] += 1

    total = sum(v for k, v in done.items() if k != "already applied earlier")
    say(f"answers found: {len(answers)}, applied now: {total}")
    for k, v in done.most_common():
        say(f"  {k:24} {v}")
    for attr in sorted({x for x, _ in per_attr}):
        n = sum(v for (x, _), v in per_attr.items() if x == attr)
        say(f"  {attr:18} corrected {per_attr[(attr, 'checked (corrected)')]}/{n}, "
            f"unsure {per_attr[(attr, 'checked (unsure)')]}")
    for p in problems:
        say("  ! " + p)
    allst = Counter(str(r[ci["status"]].value) for r in index.values() if r[ci["split"]].value == split)
    chk = sum(v for k, v in allst.items() if k.startswith("checked"))
    rate = f" = {allst['checked (corrected)'] / chk:.0%}" if chk else ""
    say(f"{split} labels in total: {chk} checked, {allst['not checked yet']} not checked yet; corrected so far "
        f"{allst['checked (corrected)']}/{chk}{rate}, unsure {allst['checked (unsure)']}")
    if dry_run:
        say("dry run: nothing saved")
    elif total:
        bak = SET / "backup_before_apply_checks"
        bak.mkdir(exist_ok=True)
        shutil.copy2(LABELS, bak / "labels.xlsx")
        wb.save(LABELS)
        say("saved labels.xlsx (backup in labelling_set/backup_before_apply_checks)")
    return total


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", choices=["test", "dev"], default="test")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    try:
        apply(collect(a.split), a.split, a.dry_run)
    except Blocked as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()

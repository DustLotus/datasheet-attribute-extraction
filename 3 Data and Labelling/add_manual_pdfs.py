#!/usr/bin/env python3
"""
Add hand-downloaded datasheets to the dataset.

Save the PDFs from manual_download_list.html into datasheet_dataset/manual_pdfs,
then run:
    python add_manual_pdfs.py

A file is matched to its part by ID (M01.pdf) or by the file name in its link.
Each match is copied to pdfs/<sha1>.pdf and added to metadata.jsonl with
"source": "manual", so the report can tell these apart from automatic downloads.
Running it again is safe: files already added are skipped.
"""
import argparse
import hashlib
import json
import shutil
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent


def match(path, picks_by_id, picks_by_name):
    stem = path.stem.upper()
    for pick_id, pick in picks_by_id.items():
        if stem == pick_id or stem.startswith(pick_id + " ") or stem.startswith(pick_id + "_"):
            return pick
    return picks_by_name.get(path.name.lower())


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", default=str(SCRIPT_DIR / "datasheet_dataset"))
    ap.add_argument("--list", default=str(SCRIPT_DIR / "manual_list.json"))
    args = ap.parse_args()

    dataset = Path(args.dataset)
    inbox = dataset / "manual_pdfs"
    meta_path = dataset / "metadata.jsonl"
    picks = json.loads(Path(args.list).read_text(encoding="utf-8"))
    picks_by_id = {p["id"]: p for p in picks}
    picks_by_name = {p["url_filename"].lower(): p for p in picks if p.get("url_filename")}

    known_hashes, known_ids = set(), set()
    if meta_path.exists():
        with open(meta_path, encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                known_hashes.add(row.get("sha1"))
                known_ids.add(row.get("manual_id"))

    added, skipped, problems = 0, 0, []
    for path in sorted(inbox.glob("*")):
        if not path.is_file():
            continue
        pick = match(path, picks_by_id, picks_by_name)
        if pick is None:
            problems.append(f"{path.name}: no match. Rename it to its ID, such as M01.pdf")
            continue
        data = path.read_bytes()
        if not data[:1024].lstrip().startswith(b"%PDF"):
            problems.append(f"{path.name}: not a real PDF, so download it again")
            continue
        sha1 = hashlib.sha1(data).hexdigest()
        if pick["id"] in known_ids or sha1 in known_hashes:
            skipped += 1
            continue
        shutil.copyfile(path, dataset / "pdfs" / f"{sha1}.pdf")
        record = {k: pick.get(k) for k in (
            "part_number", "manufacturer", "category", "description", "parameters",
            "datasheet_url", "product_url", "search_keyword")}
        record.update(source="manual", manual_id=pick["id"], sha1=sha1,
                      file=f"pdfs/{sha1}.pdf", duplicate_content=False,
                      downloaded_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
        with open(meta_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        known_hashes.add(sha1)
        known_ids.add(pick["id"])
        added += 1

    missing = [p["id"] for p in picks if p["id"] not in known_ids]
    print(f"Added {added}, already in the dataset {skipped}.")
    print(f"Still missing: {', '.join(missing) if missing else 'none'}")
    for problem in problems:
        print("Problem:", problem)


if __name__ == "__main__":
    main()

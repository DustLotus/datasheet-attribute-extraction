#!/usr/bin/env python3
"""
Choose the public datasheets to label, balanced by component type and maker.

Needs pdftotext (poppler) on the PATH. Run:
    python select_labelling_set.py

Output (in labelling_set/, next to this script):
    pdfs/L01_<maker>_<part>.pdf    copies of the chosen datasheets
    labelling_set.csv              one row each, opens in Excel

Rules:
  * BUCKETS sets how many PDFs come from each component type (38 + 12 = 50).
    The type comes from Digi-Key's category and description, not the search term.
  * Dev boards, computers, flyers, catalogs and files marked confidential are left out.
  * At most MAX_PER_MAKER PDFs per manufacturer, and FOCUS_MAKERS go first,
    because automatic download under-represents them.
  * At most one PDF per maker in each component type.
  * Normal PDFs have MIN_PAGES to MAX_PAGES pages (MAX_PAGES_COMPUTE for compute and
    memory, because microcontroller datasheets are long). IMAGE_ONLY PDFs with almost no
    text are included on purpose, so OCR is tested on files that really need it.
  * Split: both PDFs from a maker stay on the same side, so the test set checks
    layouts the rules and prompts were not tuned on.
  * The fixed SEED makes the result repeatable.

L27, L29 and L35 were replaced by hand after this script ran, and three component
types were corrected. See the note column in labelling_set.csv and the Project Log.
Rerunning with --overwrite removes those changes.
"""
import csv
import json
import random
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DATASET = SCRIPT_DIR / "datasheet_dataset"
OUT = SCRIPT_DIR / "labelling_set"
SEED = 2026
MAX_PER_MAKER = 2
FOCUS_PER_MAKER = 2
MIN_PAGES, MAX_PAGES = 2, 60
MAX_PAGES_COMPUTE = 150
IMAGE_ONLY = 3
DEV_SIZE = 15
HAND_FIRST = 16
FOCUS_MAKERS = ["analog devices", "stmicro", "nxp", "nexperia", "toshiba", "rohm",
                "onsemi", "renesas"]

# How many PDFs to take from each component type (38 + 12 = 50).
BUCKETS = {
    "Compute and memory": 7, "Power ICs": 8, "Analog and mixed signal": 7,
    "Interface and RF": 7, "Discrete semiconductors": 5, "Sensors": 4,
    "Resistors": 2, "Capacitors": 2, "Other passives and protection": 2,
    "Connectors": 2, "Batteries": 1, "DC motors": 1,
    "Electromechanical and displays": 2,
}
# Digi-Key's top-level category says what the part really is. Search terms do not:
# a "DC motor" search mostly returns motor driver ICs.
CATEGORY_BUCKETS = {
    "Sensors, Transducers": "Sensors",
    "RF and Wireless": "Interface and RF",
    "Connectors, Interconnects": "Connectors",
    "Discrete Semiconductor Products": "Discrete semiconductors",
    "Optoelectronics": "Discrete semiconductors",
    "Isolators": "Discrete semiconductors",
    "Circuit Protection": "Other passives and protection",
    "Crystals, Oscillators, Resonators": "Other passives and protection",
    "Filters": "Other passives and protection",
    "Inductors, Coils, Chokes": "Other passives and protection",
    "Capacitors": "Capacitors",
    "Resistors": "Resistors",
    "Potentiometers, Variable Resistors": "Resistors",
    "Memory - Modules, Cards": "Compute and memory",
    "Battery Products": "Batteries",
    "Power Supplies - Board Mount": "Electromechanical and displays",
    "Relays": "Electromechanical and displays",
    "Switches": "Electromechanical and displays",
    "Audio Products": "Electromechanical and displays",
}
# Not component datasheets, so they are left out of the labelling set.
EXCLUDED_CATEGORIES = {"Development Boards, Kits, Programmers", "Computer Equipment",
                       "Industrial Automation and Controls"}
EXCLUDED_TEXT = re.compile(r"confidential|flyer|brochure|catalog", re.I)
IC_RULES = [
    ("Compute and memory", r"\b(mcu|mpu|microcontroller|microprocessor|fpga|cpld|flash|"
                           r"dram|sram|sdram|eeprom|emmc|memory)\b"),
    ("Power ICs", r"\b(regulator|reg|ldo|dc.?dc|pmic|charger|load switch|power switch|"
                  r"power sw|fixed output|fixed out|"
                  r"gate driver|motor driver|led driver|voltage reference|switcher|"
                  r"offline|converter)\b"),
    ("Interface and RF", r"\b(transceiver|txrx|xltr|interface|usb|ethernet|uart|i2c|can|rs-?485|"
                         r"lvds|serializer|translator|level shift\w*|rf)\b"),
]


def bucket_of(row):
    category = row.get("category") or ""
    description = (row.get("description") or "").lower()
    if category in EXCLUDED_CATEGORIES:
        return None
    if category.startswith("Motors"):
        return None if "stepper" in description else "DC motors"
    if category in CATEGORY_BUCKETS:
        if "display" in description or "lcd" in description or "oled" in description:
            return "Electromechanical and displays"
        return CATEGORY_BUCKETS[category]
    if category == "Integrated Circuits (ICs)":
        for name, pattern in IC_RULES:
            if re.search(pattern, description):
                return name
        return "Analog and mixed signal"
    return None


def inspect(path):
    text = subprocess.run(["pdftotext", "-q", str(path), "-"], capture_output=True
                          ).stdout.decode("utf-8", "ignore")
    pages = max(text.count("\f"), 1)
    chars = len("".join(text.split()))
    cjk = sum("一" <= c <= "鿿" for c in text)
    title = next((" ".join(l.split()) for l in text.splitlines() if len(l.strip()) > 8), "")
    return pages, chars / pages, cjk, title[:70], bool(EXCLUDED_TEXT.search(text[:3000]))


def is_focus(maker):
    return next((f for f in FOCUS_MAKERS if f in (maker or "").lower()), None)


def main():
    if OUT.exists() and "--overwrite" not in sys.argv:
        sys.exit(f"{OUT} already exists. Running this replaces the whole folder, so "
                 "anything saved there is lost. Use --overwrite if you really want that.")
    rng = random.Random(SEED)
    rows = {}
    with open(DATASET / "metadata.jsonl", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            rows.setdefault(row["sha1"], row)

    pool = []
    for row in sorted(rows.values(), key=lambda r: r["sha1"]):
        bucket = bucket_of(row)
        if bucket is None:
            continue
        pages, per_page, cjk, title, excluded = inspect(DATASET / row["file"])
        if excluded:
            continue
        kind = "image only" if per_page < 50 else "text" if per_page >= 300 else "little text"
        # Microcontroller datasheets are long by nature, and a hard case worth keeping.
        limit = MAX_PAGES_COMPUTE if bucket == "Compute and memory" else MAX_PAGES
        ok_length = MIN_PAGES <= pages <= limit or (kind == "image only" and pages <= limit)
        if kind == "little text" or cjk > 200 or not ok_length:
            continue
        pool.append({**row, "bucket": bucket, "pages": pages, "kind": kind, "title": title})
    rng.shuffle(pool)

    chosen, makers, terms, maker_types = [], Counter(), Counter(), set()
    need = dict(BUCKETS)

    def take(item):
        chosen.append(item)
        makers[item["manufacturer"]] += 1
        terms[item["search_keyword"]] += 1
        need[item["bucket"]] -= 1
        maker_types.add((item["manufacturer"], item["bucket"]))

    def allowed(item):
        # One per maker per type: two datasheets of the same kind from one maker
        # usually share a layout, so they add little variety.
        return (item not in chosen and need[item["bucket"]] > 0
                and makers[item["manufacturer"]] < MAX_PER_MAKER
                and (item["manufacturer"], item["bucket"]) not in maker_types)

    # 1. Files that really need OCR.
    for item in [p for p in pool if p["kind"] == "image only"]:
        if sum(c["kind"] == "image only" for c in chosen) < IMAGE_ONLY and allowed(item):
            take(item)

    # 2. The makers the automatic download missed.
    focus_count = Counter()
    for item in pool:
        focus = is_focus(item["manufacturer"])
        if (focus and item["kind"] == "text" and focus_count[focus] < FOCUS_PER_MAKER
                and allowed(item) and terms[item["search_keyword"]] == 0):
            take(item)
            focus_count[focus] += 1

    # 3. Fill each bucket, spreading over search terms and new makers.
    for name in BUCKETS:
        while need[name] > 0:
            options = [p for p in pool if p["bucket"] == name and p["kind"] == "text"
                       and allowed(p)]
            if not options:
                print(f"Not enough PDFs for {name}: {need[name]} short")
                break
            take(min(options, key=lambda p: (terms[p["search_keyword"]],
                                             makers[p["manufacturer"]])))

    # Split by maker, so no maker is on both sides.
    groups = defaultdict(list)
    for item in chosen:
        groups[item["manufacturer"]].append(item)
    names = sorted(groups)
    rng.shuffle(names)
    dev = 0
    for name in names:
        side = "dev" if dev + len(groups[name]) <= DEV_SIZE else "test"
        dev += len(groups[name]) if side == "dev" else 0
        for item in groups[name]:
            item["split"] = side

    order = list(BUCKETS)
    chosen.sort(key=lambda c: (order.index(c["bucket"]), c["manufacturer"], c["part_number"]))
    step = len(chosen) / HAND_FIRST
    hand = {int(i * step) for i in range(HAND_FIRST)}

    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "pdfs").mkdir(parents=True)
    fields = ["id", "file", "manufacturer", "part_number", "component_type", "search_term",
              "pages", "text_type", "split", "label_by_hand_first", "source", "first_text_line"]
    with open(OUT / "labelling_set.csv", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for n, item in enumerate(chosen, 1):
            label_id = f"L{n:02d}"
            safe = re.sub(r"[^A-Za-z0-9.-]+", "-",
                          f"{(item['manufacturer'] or '').split()[0]}_{item['part_number']}")
            name = f"{label_id}_{safe[:50]}.pdf"
            shutil.copyfile(DATASET / item["file"], OUT / "pdfs" / name)
            writer.writerow({
                "id": label_id, "file": f"pdfs/{name}", "manufacturer": item["manufacturer"],
                "part_number": item["part_number"], "component_type": item["bucket"],
                "search_term": item["search_keyword"], "pages": item["pages"],
                "text_type": item["kind"], "split": item["split"],
                "label_by_hand_first": "yes" if n - 1 in hand else "no",
                "source": item.get("source"), "first_text_line": item["title"]})
    print(f"Chosen {len(chosen)} of {len(pool)} usable PDFs -> {OUT}")


if __name__ == "__main__":
    main()

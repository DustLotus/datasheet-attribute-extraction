"""Approach A: text + rules (time plan phase 3).

Reads the text from the shared loader and finds each attribute with keywords and regular expressions.
No model, no training: every decision is a rule written below, so every answer can be explained.
The rules are tuned on the development set only.

Usage:
    py -3 approach_a.py --split dev            run on the 15 development files, then score
    py -3 approach_a.py L06 --explain          show the answers and where they came from for one file
"""
import argparse, re, sys, time
from collections import Counter

import loader
from common import ATTRS, Answer, NOT_STATED, RUNS, ids_for_split, log_run, targets, write_predictions

VERSION = "A5"
# A1: first rules. A2: title-like names, no family lists as part numbers, '8-SOP' and 'DFN2X2-8' packages,
#     pins from package names, no absolute-maximum voltages, 'TEMP. RANGE' / TCASE / '85 | °C' temperatures.
# A3: package names and standards (SOT-23, ATA/ATAPI-8) are not part numbers; names with measurements or
#     full sentences score lower. Tuning stopped here to avoid fitting the 15 development files too closely.
# A4: input is now the PDF plus the target part number (decision 28 Nov). The part number is the printed form of
#     the target, and package, pins, temperature and voltage are read from the target's own row when it is found.
# A5: SOT-23 / TO-220 style numbers are not pin counts; N-pin phrases beat package names; if the target is not
#     printed in the PDF the part number is NOT_STATED instead of a guess. Tuning stopped here.

# ---------------- helpers ----------------
DASH = "‐‑‒–—−~～"
def clean(s):
    for d in DASH:
        s = s.replace(d, "-")
    s = s.replace("÷", " to ").replace("℃", "°C").replace("ºC", "°C").replace("˚C", "°C")
    # full-width letters and digits (for example ＳＫＲＫ) to normal ones
    s = "".join(chr(ord(c) - 0xFEE0) if 0xFF01 <= ord(c) <= 0xFF5E else c for c in s)
    return s


def lines_of(doc):
    """[(page, line)] for all pages with text, cleaned."""
    out = []
    for p in doc.pages:
        for l in clean(p.text).splitlines():
            l = l.strip()
            if l:
                out.append((p.number, l))
    return out


def window(lines, i, n=8):
    return " | ".join(l for _, l in lines[i:i + n])


NUM = r"[-+]?\d+(?:\.\d+)?"

# ---------------- component name ----------------
NOUNS = ("regulator", "driver", "mosfet", "transistor", "diode", "rectifier", "amplifier", "sensor", "switch",
         "transceiver", "microcontroller", "mcu", "memory", "flash", "eeprom", "capacitor", "resistor", "fuse",
         "crystal", "oscillator", "connector", "jack", "led", "module", "controller", "converter", "adc", "dac",
         "inverter", "motor", "antenna", "photocoupler", "optocoupler", "imu", "multiplexer", "ssd", "card",
         "pld", "cpld", "fpga", "display", "lcd", "socket", "holder", "retainer", "battery", "relay", "bridge",
         "buffer", "gate", "logic", "comparator", "reference", "charger", "isolator", "filter", "inductor")
NAME_SKIP = re.compile(r"datasheet|data sheet|www\.|copyright|©|rev\.|revision|page \d|features|description|"
                       r"subject to change|all rights", re.I)


SENTENCE = re.compile(r"\b(is|are|was|allows?|provides?|responds?|offers?|can|will|which|that|this|these|"
                      r"designed|used|include[sd]?)\b", re.I)


def find_name(doc, lines):
    first_pg = (doc.pages_of_kind("text", "drawing") or [1])[0]
    first = [(pg, l) for pg, l in lines if pg == first_pg][:60]
    best, in_apps = None, False
    for idx, (pg, l) in enumerate(first):
        low = l.lower()
        if re.match(r"applications?\b", low):
            in_apps = True
        elif re.match(r"(features|description|overview|benefits)\b", low):
            in_apps = False
        if in_apps or NAME_SKIP.search(l) or len(l) > 110 or len(l) < 4:
            continue
        hits = [n for n in NOUNS if re.search(rf"\b{n}s?\b", low)]
        if hits:
            words = len(l.split())
            caps = sum(1 for w in l.split() if w[:1].isupper()) / max(words, 1)
            measured = len(re.findall(r"\d+(?:\.\d+)?\s*(?:mA|µA|uA|V|W|Hz|kHz|MHz|%|°C|mm)\b", l))
            score = (len(hits) * 10 + 8 * caps - (15 if SENTENCE.search(l) else 0) - 6 * measured
                     - (10 if l.endswith(".") or re.search(r"[a-z]\.\s", l) else 0)
                     - (8 if re.match(r"[\-•▪■�I]\s", l) else 0) - max(0, words - 12) * 2
                     + max(0, 10 - idx / 3))
            if not best or score > best[0]:
                best = (score, pg, l)
    if not best:
        return Answer()
    name = re.sub(r"^[\-•▪■�\s]+", "", best[2]).strip(" .:,")
    return Answer(name, best[1], best[2])


# ---------------- part number ----------------
PN = re.compile(r"(?<![A-Za-z0-9])([A-Z0-9][A-Z0-9\-/#,.+]{3,38}[A-Z0-9])(?![A-Za-z0-9])")
PN_SKIP = re.compile(r"^(?:\d+(?:\.\d+)?[A-Z]{0,3}|[A-Z]+|DS\d+.*|REV.*|ISO\d+.*|AEC-Q\d+.*|JESD.*|IEC.*|EN\d+.*|"
                     r"RoHS.*|UL\d+.*|[A-Z]\d|\d+[KMG]HZ|.*(?:MHZ|KHZ|GHZ|MA|MW|DBM|VDC|VAC)|[0-9.,/+-]+)$", re.I)
ORDER_KW = re.compile(r"order(?:ing)?\s*(?:information|code|number|guide|part)|orderable|part\s*number|"
                      r"product\s*(?:code|number)|type\s*number", re.I)


def find_part_number(doc, lines):
    order_pages = {pg for pg, l in lines if ORDER_KW.search(l)}
    first_page = doc.pages_of_kind("text", "drawing")[:1]
    title_lines = {l for pg, l in [x for x in lines if x[0] in first_page][:8]}
    count, where = Counter(), {}
    for pg, l in lines:
        for m in PN.finditer(l):
            tok = m.group(1).strip(".,")
            if PN_SKIP.match(tok) or not re.search(r"\d", tok) or not re.search(r"[A-Z]", tok):
                continue
            # family lists (LT1070/LT1071, MCP1401/02) and postal codes (CH-9552) are not part numbers
            if re.search(r"\d/[A-Z]*\d", tok) or re.fullmatch(r"[A-Z]{1,2}-\d{4,5}", tok):
                continue
            # package names and standards are not part numbers (A3)
            if PKG.fullmatch(tok) or re.match(r"(ATA|ATAPI|USB|PCI|SATA|JEDEC|IPC|EIA|MIL|CR\d{4})", tok):
                continue
            w = 1 + (3 if pg in order_pages else 0) + (2 if pg in first_page else 0)
            if pg in first_page and l in title_lines:
                w += 4
            count[tok] += w
            where.setdefault(tok, (pg, l))
    if not count:
        return Answer()
    # prefer the longest code among the most frequent family: a longer code that starts with a frequent stem
    top = count.most_common(12)
    best_tok, best_score = None, -1
    for tok, c in top:
        stem_bonus = sum(cc for t2, cc in top if t2 != tok and tok.startswith(t2))
        score = c + 0.5 * stem_bonus + (2 if where[tok][0] in order_pages else 0)
        if score > best_score:
            best_tok, best_score = tok, score
    pg, l = where[best_tok]
    return Answer(best_tok, pg, l)


# ---------------- voltage ----------------
V_KW = re.compile(r"supply\s*voltage|input\s*voltage|operating\s*voltage|rated\s*voltage|working\s*voltage|"
                  r"power\s*supply|\bV\s?(?:CC|DD|IN|M|BB|S|DSS|RRM|R|CEO)\b|reverse\s*voltage|isolation\s*voltage|"
                  r"maximum\s*ratings?\b.*V|voltage\s*rating", re.I)
V_BAD = re.compile(r"logic|input\s*(?:high|low)|threshold|output\s*voltage|reference|ripple|drop|offset|"
                   r"storage|esd|hbm|cdm|clamp|surge|transient|noise|forward\s*voltage\s*drop", re.I)
RANGE_V = re.compile(rf"(?<![\d.])({NUM})\s*V?\s*(?:to|-)\s*({NUM})\s*(V(?:\s?AC|\s?DC)?)\b", re.I)
SINGLE_V = re.compile(rf"(?<![\d.])({NUM})\s*(V(?:\s?AC|\s?DC|\s?r\.?m\.?s\.?)?)\b(?!/)", re.I)


def fmt_v(a, b=None, unit="V"):
    ac = "AC" if re.search(r"ac|rms", unit, re.I) else ""
    f = lambda x: f"{float(x):g}"
    return f"{f(a)} to {f(b)} V{ac}" if b is not None and float(a) != float(b) else f"{f(a)} V{ac}"


def table_range(win):
    """'Supply Voltage | VDD | 1.9 | 3.0 | 3.6 | V' -> (1.9, 3.6)."""
    m = re.search(rf"((?:{NUM}\s*\|\s*){{1,3}})(?:-\s*\|\s*)?V\b", win)
    if not m:
        return None
    nums = [float(x) for x in re.findall(NUM, m.group(1))]
    nums = [x for x in nums if 0 < abs(x) < 100000]
    if not nums:
        return None
    return (min(nums), max(nums)) if len(nums) > 1 else (nums[0], None)


def find_voltage(doc, lines):
    roc_pages = {pg for pg, l in lines if re.search(r"recommended\s+operating|operating\s+conditions?|"
                                                   r"operating\s+ranges?", l, re.I)}
    cands = []
    for i, (pg, l) in enumerate(lines):
        if not V_KW.search(l) or V_BAD.search(l):
            continue
        win = window(lines, i, 7)
        prio = 3 if pg in roc_pages else (2 if pg == 1 else 1)
        m = RANGE_V.search(l) or RANGE_V.search(win[:200])
        if m and 0 <= float(m.group(1)) < float(m.group(2)):   # negative lower bound = absolute maximum
            cands.append((prio + 1, i, fmt_v(m.group(1), m.group(2), m.group(3)), pg, l))
            continue
        t = table_range(win)
        if t and t[0] >= 0 and (pg in roc_pages or re.search(r"supply\s*voltage", l, re.I)):
            cands.append((prio, i, fmt_v(*t), pg, l))
            continue
        m = SINGLE_V.search(l) or SINGLE_V.search(win[:120])
        if m and re.search(r"rated|isolation|reverse|VDSS|VRRM|VCEO|maximum|supply|operating", l, re.I):
            cands.append((prio - 1, i, fmt_v(m.group(1), None, m.group(2)), pg, l))
    if not cands:
        return Answer()
    cands.sort(key=lambda c: (-c[0], c[1]))
    _, _, v, pg, l = cands[0]
    return Answer(v, pg, l)


# ---------------- package and pins ----------------
PKG = re.compile(r"\b((?:\d{1,3}-)?(?:U-|P-|H|V|W|T|X|LF|S)?(?:LQFP|TQFP|QFP|QFN|DFN|SON|TSON|SOIC|SOP|SSOP|MSOP|TSOP|SOT|TO|"
                 r"DPAK|D2PAK|BGA|FBGA|LGA|CLGA|PLCC|DIP|PDIP|SOD|SC|HSOP|HTSOP|InSOP|WLCSP|CSP|NSOIC|SOICW|"
                 r"Minimold)(?:[-\s]?\d{1,4}[A-Z]?(?:[-xX×]\d+(?:\.\d+)?)*(?:-\d+[A-Z]?)?)?)\b")
SIZE = re.compile(r"\b(0201|0402|0603|0805|1206|1210|2010|2512|2410|1005|1608|2012|3216)\b(?:\s*(?:size|\(|inch|EIA))",
                  re.I)
PINS = re.compile(r"\b(\d{1,3})\s*[- ]?\s*(?:pin|pins|lead|leads|ball|balls|land|lands|pad|pads|position|"
                  r"positions|L)\b(?!\s*(?:spacing|pitch))", re.I)
PINS_IN_NAME = re.compile(r"(?:LQFP|TQFP|QFN|DFN|SOIC|SOP|SSOP|TSSOP|MSOP|TSOP|SOT\-?23|BGA|LGA|PLCC|WQFN|SON|"
                          r"QFP|CLGA|FBGA)[-\s]?(\d{1,3})\b|\b(\d{1,3})P\d?C?\b", re.I)


def pins_from_package(tok):
    """'8-SOP' -> 8, 'DFN2X2-8' -> 8, 'LQFP64' -> 64, 'TSSOP5' -> 5.
    The number in SOT-23, SOT-223, TO-220, SC-70 or SOD-123 is a family name, not a pin count (A5)."""
    if re.fullmatch(r"(?:SOT|TO|SC|SOD|DO)-?\d+", tok, re.I):
        return None
    m = (re.match(r"(\d{1,3})-", tok) or re.search(r"-(\d{1,3})[A-Z]?$", tok)
         or re.fullmatch(r"[A-Za-z\-]+?(\d{1,3})[A-Z]?", tok))
    return int(m.group(1)) if m and 2 <= int(m.group(1)) <= 999 else None


def find_package_and_pins(doc, lines):
    order_pages = {pg for pg, l in lines if ORDER_KW.search(l)}
    first_page = (doc.pages_of_kind("text", "drawing") or [1])[0]
    pk, pk_where = Counter(), {}
    pins, pins_where = Counter(), {}
    for pg, l in lines:
        w = 1 + (3 if pg in order_pages else 0) + (2 if pg == first_page else 0)
        for m in PKG.finditer(l):
            tok = m.group(1)
            if tok.upper() in ("TO", "SC", "SON", "SOP", "CSP") or re.fullmatch(r"TO\d?|SC\d{3,}", tok):
                continue
            pk[tok] += w + (1 if re.search(r"\d", tok) else 0)
            pk_where.setdefault(tok, (pg, l))
        for m in SIZE.finditer(l):
            pk[m.group(1)] += w + 1
            pk_where.setdefault(m.group(1), (pg, l))
        for m in PINS.finditer(l):
            n = int(m.group(1))
            if 2 <= n <= 999:
                pins[n] += w
                pins_where.setdefault(n, (pg, l))
    pkg = Answer()
    if pk:
        tok = pk.most_common(1)[0][0]
        pkg = Answer(tok, *pk_where[tok])
    pin = Answer()
    if pins:
        n = pins.most_common(1)[0][0]
        pin = Answer(str(n), *pins_where[n])
    if pkg.value != NOT_STATED:
        n = pins_from_package(pkg.value)
        if n and (pin.value == NOT_STATED or pkg.page in order_pages):
            pin = Answer(str(n), pkg.page, pkg.evidence)
    return pkg, pin


# ---------------- temperature ----------------
T_KW = re.compile(r"temp\.?\s*range|\bT\s?CASE\b|operating\s*(?:ambient\s*)?temp|ambient\s*temp|temperature\s*range|operating\s*range|"
                  r"\bT\s?(?:A|amb|opr|OPR|op)\b|\bTa\s*=|temperature\s*grade|industrial|commercial|"
                  r"junction\s*temp|\bTJ\b|\bTch\b|case\s*temp", re.I)
T_BAD = re.compile(r"storage|stg|solder|reflow|lead\s*temp|peak|thermal\s*resistance|derat|shutdown|TSD|"
                   r"=\s*25|at\s*25", re.I)
RANGE_T = re.compile(rf"({NUM})\s*°?\s*C?\s*(?:to|-|\.\.\.|…|\|)\s*\+?({NUM})\s*\|?\s*°?\s*C\b", re.I)
TABLE_T = re.compile(rf"(-\s?\d+)\s*\|\s*(?:-?\s*\|\s*)?(?:\d+\s*\|\s*)?\+?(\d+)\s*\|\s*°?\s*C\b")


def find_temperature(doc, lines):
    cands = []
    for i, (pg, l) in enumerate(lines):
        if not T_KW.search(l) or T_BAD.search(l):
            continue
        win = window(lines, i, 6)
        kind = 0 if re.search(r"junction|\bTJ\b|\bTch\b", l, re.I) else (1 if re.search(r"case", l, re.I) else 2)
        for src in (l, win[:220]):
            m = RANGE_T.search(src) or TABLE_T.search(src)
            if m:
                lo, hi = float(m.group(1).replace(" ", "")), float(m.group(2))
                if lo < hi and -70 <= lo <= 30 and 50 <= hi <= 200 and not T_BAD.search(src[:m.end()]):
                    cands.append((kind, -i, f"{lo:g} to {hi:g} °C", pg, l))
                    break
    if not cands:
        return Answer()
    cands.sort(key=lambda c: (-c[0], -c[1]))
    _, _, v, pg, l = cands[0]
    return Answer(v, pg, l)


# ---------------- run ----------------
# ---------------- target part number (A4) ----------------
def _compact_map(s):
    """Upper-case letters and digits only, with the index of each in the original string."""
    chars, idx = [], []
    for k, ch in enumerate(s):
        if ch.isalnum():
            chars.append(ch.upper()); idx.append(k)
    return "".join(chars), idx


def find_target(lines, target):
    """Where the target part number is printed.
    Returns (printed form, page, [line indexes], exact?) or None.
    Tries the full number first (ignoring spaces, dashes, commas and dots), then shorter and shorter
    beginnings of it, down to half its length, so 'BAT54VV,115' finds 'BAT54VV' and 'LT1070HVCT#PBF' finds
    'LT1070HVCT'. A shorter match must end where the printed code ends."""
    t, _ = _compact_map(clean(target))
    if len(t) < 3:
        return None
    for n in range(len(t), max(4, len(t) // 2) - 1, -1):
        sub, found, printed, page = t[:n], [], None, None
        for i, (pg, l) in enumerate(lines):
            comp, idx = _compact_map(l)
            k = comp.find(sub)
            if k < 0:
                continue
            start, end = idx[k], idx[k + n - 1] + 1
            if n < len(t) and end < len(l) and l[end].isalnum():
                continue                        # 'LT1070' inside 'LT1070CK' is not a match
            found.append(i)
            if printed is None:
                printed, page = l[start:end].strip(), pg
        if found:
            return printed, page, found, n == len(t)
    return None


def near_target(lines, idxs, regex, before=6, after=8):
    """The match of `regex` closest to a line where the target is printed (same page only)."""
    best = None
    for i in idxs:
        pg = lines[i][0]
        for j in range(max(0, i - before), min(len(lines), i + after + 1)):
            if lines[j][0] != pg:
                continue
            m = regex.search(lines[j][1])
            if m and (best is None or abs(j - i) < best[0]):
                best = (abs(j - i), m, lines[j])
    return best


def target_answers(lines, target):
    """Part number, and package / pins / temperature / voltage from the target's own row, if found."""
    hit = find_target(lines, target)
    if not hit:
        return {}
    printed, page, idxs, exact = hit
    out = {"part_number": Answer(printed, page, lines[idxs[0]][1])}
    m = near_target(lines, idxs, PKG)
    if m and not re.fullmatch(r"TO\d?|SC|SON|SOP|CSP|SC\d{3,}", m[1].group(1), re.I):
        out["package_type"] = Answer(m[1].group(1), m[2][0], m[2][1])
        n = pins_from_package(m[1].group(1))
        if n:
            out["pin_count"] = Answer(str(n), m[2][0], m[2][1])
    m = near_target(lines, idxs, PINS)          # an 'N-pin' / 'N-lead' phrase beats a number in a package name
    if m and 2 <= int(m[1].group(1)) <= 999:
        out["pin_count"] = Answer(m[1].group(1), m[2][0], m[2][1])
    m = near_target(lines, idxs, RANGE_T) or near_target(lines, idxs, TABLE_T)
    if m and not T_BAD.search(m[2][1]):
        lo, hi = float(m[1].group(1).replace(" ", "")), float(m[1].group(2))
        if lo < hi and -70 <= lo <= 30 and 50 <= hi <= 200:
            out["temperature_range"] = Answer(f"{lo:g} to {hi:g} °C", m[2][0], m[2][1])
    m = near_target(lines, idxs, RANGE_V, before=2, after=4)
    if m and 0 <= float(m[1].group(1)) < float(m[1].group(2)):
        out["voltage"] = Answer(fmt_v(m[1].group(1), m[1].group(2), m[1].group(3)), m[2][0], m[2][1])
    return out


def extract(doc_id, target=None):
    """All six attributes. `target` is the part number the user is asking about (from labelling_set.csv)."""
    t0 = time.perf_counter()
    doc = loader.load(doc_id)
    lines = lines_of(doc)
    pkg, pins = find_package_and_pins(doc, lines)
    ans = {
        "component_name": find_name(doc, lines),
        "part_number": find_part_number(doc, lines),
        "voltage": find_voltage(doc, lines),
        "pin_count": pins,
        "package_type": pkg,
        "temperature_range": find_temperature(doc, lines),
    }
    if target:
        found = target_answers(lines, target)
        ans.update(found)                            # the target's own row wins over the general rules
        if "part_number" not in found:               # target not printed: do not guess another number (A5)
            ans["part_number"] = Answer()
    return ans, time.perf_counter() - t0 + doc.seconds


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target", nargs="?")
    ap.add_argument("--split", choices=["dev", "test", "all"])
    ap.add_argument("--explain", action="store_true")
    ap.add_argument("--note", default="")
    a = ap.parse_args()
    if a.target:
        ans, secs = extract(a.target, targets().get(a.target))
        for k in ATTRS:
            x = ans[k]
            print(f"{k:18} {x.value!s:40} p{x.page}  <- {x.evidence[:90] if a.explain else ''}")
        print(f"{secs:.2f} s")
        return
    if not a.split:
        ap.error("give a file ID or --split")
    if a.split == "test":
        print("Running on the TEST set. Do this once, after tuning is finished (time plan phase 6).")
    results = []
    tg = targets()
    for i in ids_for_split(a.split):
        ans, secs = extract(i, tg[i])
        results.append((i, ans, secs, 0.0))
    out = write_predictions(RUNS / f"approach_a_{VERSION}_{a.split}.jsonl", "A", results)
    import score
    labels = score.load_labels(None if a.split == "all" else a.split)
    preds, meta = score.load_predictions(out)
    c, detail = score.score(labels, preds)
    s = score.report(c, meta)
    s["name_f1"] = score.prf(c["component_name"])[2]
    s["seconds"] = sum(r[2] for r in results) / len(results)
    import csv
    with open(RUNS / f"approach_a_{VERSION}_{a.split}_details.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0])); w.writeheader(); w.writerows(detail)
    log_run("A", VERSION, a.split, out, s, a.note)
    print("written", out)


if __name__ == "__main__":
    main()

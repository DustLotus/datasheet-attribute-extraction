#!/usr/bin/env python3
"""
Datasheet downloader for the datasheet-extraction project.

Pulls datasheet PDFs plus parametric data (used later as partial labels) from
the Digi-Key and Mouser APIs, across many component categories.

Output (in OUT_DIR, default datasheet_dataset next to this script):
    pdfs/<sha1>.pdf      the downloaded PDFs (deduplicated by content hash)
    metadata.jsonl       one JSON line per PDF: part number, manufacturer,
                         category, description, parameters, source URL, etc.
    state.json           progress, so the script can be stopped and resumed

Setup:
    pip install requests
    Put the keys in a file called .env next to this script (or set them as
    environment variables, which take priority):
        DIGIKEY_CLIENT_ID, DIGIKEY_CLIENT_SECRET   (https://developer.digikey.com)
        MOUSER_API_KEY                             (https://www.mouser.com/api-hub/)
    Either provider is optional: the script uses whichever keys are present.

Usage:
    python download_datasheets.py                  # 300 PDFs, mixed component types
    python download_datasheets.py --target 3000    # continues from an earlier run
    python download_datasheets.py --target 20 --out test_run     # quick test

The mix is about 75% ICs and other semiconductors, 25% other parts (--variety-share).
The run stops at --target PDFs or at --max-gb of PDFs, whichever comes first.

Please respect each provider's terms of use and rate limits. Datasheets are the
manufacturers' copyrighted documents; keep the dataset for research use and cite
the sources in your report.
"""
import argparse
import hashlib
import json
import math
import os
import random
import sys
import time
from pathlib import Path

import requests

SCRIPT_DIR = Path(__file__).resolve().parent

# Many different component families, so the dataset is diverse.
# Each keyword is paged through both APIs.
KEYWORDS = [
    # compute and memory
    "microprocessor", "microcontroller", "FPGA", "CPLD", "DDR4 SODIMM", "DDR5 DIMM",
    "DDR3 memory module", "DRAM", "SRAM", "NOR flash", "NAND flash", "EEPROM",
    "eMMC", "SD card industrial", "SSD module",
    # power
    "LDO voltage regulator", "buck converter", "boost converter", "PMIC",
    "battery charger IC", "load switch", "power MOSFET", "IGBT", "gate driver",
    "AC DC power supply module", "DC DC converter module", "voltage reference",
    # analog and mixed signal
    "operational amplifier", "instrumentation amplifier", "comparator", "ADC",
    "DAC", "audio codec", "analog switch", "analog multiplexer", "current sense amplifier",
    "temperature sensor IC", "RTD interface",
    # interface and communication
    "RS-485 transceiver", "CAN transceiver", "USB interface IC", "Ethernet PHY",
    "level shifter", "I2C GPIO expander", "UART bridge", "LVDS serializer",
    "Bluetooth module", "WiFi module", "LoRa module", "GPS module", "cellular module",
    "RF amplifier", "RF switch", "RF transceiver",
    # discrete and passives
    "Schottky diode", "Zener diode", "TVS diode", "rectifier diode", "LED",
    "bipolar transistor", "JFET", "MLCC capacitor", "aluminum electrolytic capacitor",
    "tantalum capacitor", "film capacitor", "supercapacitor", "chip resistor",
    "current sense resistor", "potentiometer", "inductor", "ferrite bead",
    "common mode choke", "crystal", "oscillator", "MEMS oscillator", "fuse",
    "PTC resettable fuse", "varistor", "thermistor", "relay", "optocoupler",
    # sensors and electromechanical
    "accelerometer", "gyroscope", "magnetometer", "pressure sensor", "humidity sensor",
    "hall effect sensor", "current sensor", "ambient light sensor", "proximity sensor",
    "image sensor", "microphone MEMS", "buzzer", "motor driver", "stepper driver",
    "DC motor", "encoder",
    # connectors and misc
    "USB connector", "board to board connector", "terminal block", "pin header",
    "FFC connector", "RJ45 connector", "SMA connector", "switch tactile",
    "display OLED", "display LCD", "touch controller", "LED driver",
    "battery holder", "lithium battery",
]

# Everything else in KEYWORDS counts as "core" (ICs and other semiconductors).
# These break up the dataset so it stays general, limited by --variety-share.
VARIETY_KEYWORDS = {
    "AC DC power supply module", "DC DC converter module",
    "MLCC capacitor", "aluminum electrolytic capacitor", "tantalum capacitor",
    "film capacitor", "supercapacitor", "chip resistor", "current sense resistor",
    "potentiometer", "inductor", "ferrite bead", "common mode choke", "crystal",
    "fuse", "PTC resettable fuse", "varistor", "thermistor", "relay",
    "buzzer", "DC motor", "encoder",
    "USB connector", "board to board connector", "terminal block", "pin header",
    "FFC connector", "RJ45 connector", "SMA connector", "switch tactile",
    "display OLED", "display LCD", "battery holder", "lithium battery",
}


def group_of(keyword):
    return "variety" if keyword in VARIETY_KEYWORDS else "core"


def load_env():
    """Read KEY=VALUE lines from .env next to this script. Blank values are ignored."""
    for name in (".env", ".env.txt"):  # Notepad often adds .txt without showing it
        path = SCRIPT_DIR / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip().strip("\"'")
            if value:
                os.environ.setdefault(key.strip(), value)


def redact(text, secrets):
    """Remove API keys from text before it is printed."""
    text = str(text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


HEADERS = {
    # some datasheet hosts reject default python-requests user agents
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 "
                   "university-research-datasheet-collector"),
    "Accept": "application/pdf,*/*",
}

MAX_PDF_BYTES = 40 * 1024 * 1024
MIN_PDF_BYTES = 5 * 1024


class Store:
    """Handles files, dedup, metadata and resume state."""

    def __init__(self, out_dir: Path):
        self.out = out_dir
        self.pdfs = out_dir / "pdfs"
        self.pdfs.mkdir(parents=True, exist_ok=True)
        self.meta_path = out_dir / "metadata.jsonl"
        self.state_path = out_dir / "state.json"
        self.seen_parts = set()
        self.seen_urls = set()
        self.unique = set()  # content hashes, so the count is real PDFs, not rows
        self.group_counts = {"core": 0, "variety": 0}
        if self.meta_path.exists():
            with open(self.meta_path, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    self.seen_parts.add((r.get("manufacturer"), r.get("part_number")))
                    self.seen_urls.add(r.get("datasheet_url"))
                    if r.get("sha1") and r["sha1"] not in self.unique:
                        self.unique.add(r["sha1"])
                        self.group_counts[group_of(r.get("search_keyword"))] += 1
        self.total_bytes = sum(p.stat().st_size for p in self.pdfs.glob("*.pdf"))
        self.state = {}
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))

    @property
    def count(self):
        return len(self.unique)

    def save_state(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self.state_path)

    def add(self, record, pdf_bytes):
        sha1 = hashlib.sha1(pdf_bytes).hexdigest()
        path = self.pdfs / f"{sha1}.pdf"
        duplicate_content = sha1 in self.unique
        if not duplicate_content:
            path.write_bytes(pdf_bytes)
            self.total_bytes += len(pdf_bytes)
            self.unique.add(sha1)
            self.group_counts[group_of(record.get("search_keyword"))] += 1
        record["sha1"] = sha1
        record["file"] = f"pdfs/{sha1}.pdf"
        record["duplicate_content"] = duplicate_content
        with open(self.meta_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.seen_parts.add((record["manufacturer"], record["part_number"]))
        self.seen_urls.add(record["datasheet_url"])
        return not duplicate_content


class RateLimiter:
    def __init__(self, per_minute):
        self.gap = 60.0 / per_minute
        self.last = 0.0

    def wait(self):
        delta = time.time() - self.last
        if delta < self.gap:
            time.sleep(self.gap - delta)
        self.last = time.time()


def normalize_url(url):
    if not url:
        return None
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    if not url.lower().startswith("http"):
        return None
    return url


def fetch_pdf(url, session):
    """Download a PDF, return bytes or None. Validates the %PDF header."""
    try:
        r = session.get(url, headers=HEADERS, timeout=45, stream=True, allow_redirects=True)
        if r.status_code != 200:
            return None
        chunks, size = [], 0
        for chunk in r.iter_content(65536):
            size += len(chunk)
            if size > MAX_PDF_BYTES:
                return None
            chunks.append(chunk)
        data = b"".join(chunks)
    except requests.RequestException:
        return None
    if len(data) < MIN_PDF_BYTES or not data[:1024].lstrip().startswith(b"%PDF"):
        return None
    return data


# ---------------------------------------------------------------- Digi-Key
class DigiKey:
    name = "digikey"
    page_size = 50

    def __init__(self, client_id, client_secret):
        self.cid, self.secret = client_id, client_secret
        self.token, self.token_exp = None, 0
        self.limiter = RateLimiter(per_minute=60)
        self.session = requests.Session()

    def _auth(self):
        if self.token and time.time() < self.token_exp - 30:
            return
        r = self.session.post(
            "https://api.digikey.com/v1/oauth2/token",
            data={"client_id": self.cid, "client_secret": self.secret,
                  "grant_type": "client_credentials"},
            timeout=30)
        if r.status_code in (400, 401, 403):
            raise ProviderStopped(f"login refused (HTTP {r.status_code}). "
                                  "Check the Client ID and Client Secret.")
        r.raise_for_status()
        j = r.json()
        self.token = j["access_token"]
        self.token_exp = time.time() + int(j.get("expires_in", 600))

    def search(self, keyword, offset):
        self._auth()
        self.limiter.wait()
        r = self.session.post(
            "https://api.digikey.com/products/v4/search/keyword",
            headers={
                "Authorization": f"Bearer {self.token}",
                "X-DIGIKEY-Client-Id": self.cid,
                "X-DIGIKEY-Locale-Site": "US",
                "X-DIGIKEY-Locale-Language": "en",
                "X-DIGIKEY-Locale-Currency": "USD",
                "Content-Type": "application/json",
            },
            json={"Keywords": keyword, "Limit": self.page_size, "Offset": offset},
            timeout=45)
        if r.status_code == 429:
            raise RateLimited("digikey")
        if r.status_code in (401, 403):
            raise ProviderStopped(f"access refused (HTTP {r.status_code}). Check the app "
                                  "is subscribed to Product Information V4.")
        r.raise_for_status()
        out = []
        for p in r.json().get("Products", []):
            desc = p.get("Description") or {}
            cat = p.get("Category") or {}
            out.append({
                "source": "digikey",
                "part_number": p.get("ManufacturerProductNumber"),
                "manufacturer": (p.get("Manufacturer") or {}).get("Name"),
                "category": cat.get("Name"),
                "description": desc.get("ProductDescription") if isinstance(desc, dict) else desc,
                "parameters": {x.get("ParameterText"): x.get("ValueText")
                               for x in p.get("Parameters", []) if x.get("ParameterText")},
                "datasheet_url": normalize_url(p.get("DatasheetUrl")),
                "product_url": p.get("ProductUrl"),
            })
        return out


# ------------------------------------------------------------------ Mouser
class Mouser:
    name = "mouser"
    page_size = 50

    def __init__(self, api_key):
        self.key = api_key
        self.limiter = RateLimiter(per_minute=20)  # free tier is 30/min
        self.session = requests.Session()

    def search(self, keyword, offset):
        self.limiter.wait()
        r = self.session.post(
            "https://api.mouser.com/api/v1/search/keyword",
            params={"apiKey": self.key},
            json={"SearchByKeywordRequest": {
                "keyword": keyword, "records": self.page_size,
                "startingRecord": offset, "searchOptions": "",
                "searchWithYourSignUpLanguage": ""}},
            timeout=45)
        if r.status_code == 429:
            raise RateLimited("mouser")
        if r.status_code in (401, 403):
            raise ProviderStopped(f"access refused (HTTP {r.status_code}). Check the API key.")
        r.raise_for_status()
        j = r.json()
        if j.get("Errors"):
            msg = str(j["Errors"])
            if "limit" in msg.lower() or "too many" in msg.lower():
                raise RateLimited("mouser")
            # e.g. an invalid key. Never treat this as "no results", or the search
            # is marked finished and skipped on the next run.
            raise ProviderStopped(f"API returned an error: {msg}")
        out = []
        for p in (j.get("SearchResults") or {}).get("Parts", []):
            out.append({
                "source": "mouser",
                "part_number": p.get("ManufacturerPartNumber"),
                "manufacturer": p.get("Manufacturer"),
                "category": p.get("Category"),
                "description": p.get("Description"),
                "parameters": {x.get("AttributeName"): x.get("AttributeValue")
                               for x in p.get("ProductAttributes", []) if x.get("AttributeName")},
                "datasheet_url": normalize_url(p.get("DataSheetUrl")),
                "product_url": p.get("ProductDetailUrl"),
            })
        return out


class RateLimited(Exception):
    pass


class ProviderStopped(Exception):
    """A problem that retrying will not fix, such as a wrong key."""


MAX_REQUEST_ERRORS_IN_A_ROW = 5


# -------------------------------------------------------------------- main
def run(args):
    load_env()
    secrets = [os.environ.get(k) for k in
               ("DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET", "MOUSER_API_KEY")]
    out_dir = Path(args.out)
    store = Store(out_dir)

    providers = []
    if os.environ.get("DIGIKEY_CLIENT_ID") and os.environ.get("DIGIKEY_CLIENT_SECRET"):
        providers.append(DigiKey(os.environ["DIGIKEY_CLIENT_ID"],
                                 os.environ["DIGIKEY_CLIENT_SECRET"]))
    if os.environ.get("MOUSER_API_KEY"):
        providers.append(Mouser(os.environ["MOUSER_API_KEY"]))
    wanted = args.providers.split(",")
    providers = [p for p in providers if p.name in wanted]
    if not providers:
        sys.exit("No API keys found. Add them to the .env file next to this script: "
                 "DIGIKEY_CLIENT_ID + DIGIKEY_CLIENT_SECRET and/or MOUSER_API_KEY.")

    dl_session = requests.Session()
    variety_quota = round(args.target * args.variety_share)
    quota = {"core": args.target - variety_quota, "variety": variety_quota}
    max_bytes = args.max_gb * 1024 ** 3
    pages_per_kw = args.pages_per_keyword
    # Taking only a few PDFs per search spreads a run over many component types.
    # The factor 2 leaves room for failed downloads and duplicates.
    per_search = args.per_search or math.ceil(
        2 * args.target / (len(KEYWORDS) * pages_per_kw * len(providers)))
    print(f"Providers: {[p.name for p in providers]} | already have {store.count} PDFs "
          f"({store.total_bytes / 1024 ** 3:.2f} GB) | target {args.target} "
          f"(core {quota['core']}, variety {quota['variety']}) | "
          f"up to {per_search} per search")

    def stop_reason():
        if store.count >= args.target:
            return "Target reached."
        if store.total_bytes >= max_bytes:
            return f"Size limit of {args.max_gb} GB reached."
        return None

    def group_full(group):
        return store.group_counts[group] >= quota[group]

    keywords = KEYWORDS[:]
    random.Random(42).shuffle(keywords)  # mix categories so a partial run is still diverse
    failures = 0
    errors_in_a_row = {}

    def drop(prov, message):
        nonlocal providers
        print(f"[{prov.name}] STOPPED: {redact(message, secrets)}")
        store.save_state()
        providers = [p for p in providers if p is not prov]

    # Round-robin: page p of every keyword before page p+1, for category diversity.
    for page in range(pages_per_kw):
        for kw in keywords:
            group = group_of(kw)
            for prov in providers:
                reason = stop_reason()
                if reason:
                    print(reason)
                    return
                if group_full(group):
                    continue
                # per_search is part of the key, so a later run with a higher
                # target goes back to these pages and takes more from them.
                key = f"{prov.name}|{kw}|{page}|{per_search}"
                if store.state.get(key):
                    continue
                try:
                    items = prov.search(kw, page * prov.page_size)
                    errors_in_a_row[prov.name] = 0
                except RateLimited:
                    drop(prov, "rate/daily limit hit. Progress is saved; re-run later "
                               "(daily quotas reset every 24h).")
                    if not providers:
                        return
                    continue
                except ProviderStopped as e:
                    drop(prov, e)
                    if not providers:
                        print("No providers left. Nothing was marked as finished, "
                              "so re-run after fixing this.")
                        return
                    continue
                except requests.RequestException as e:
                    print(f"[{prov.name}] request error for '{kw}' p{page}: "
                          f"{redact(e, secrets)}")
                    errors_in_a_row[prov.name] = errors_in_a_row.get(prov.name, 0) + 1
                    if errors_in_a_row[prov.name] >= MAX_REQUEST_ERRORS_IN_A_ROW:
                        drop(prov, f"{MAX_REQUEST_ERRORS_IN_A_ROW} request errors in a row.")
                        if not providers:
                            return
                        continue
                    time.sleep(5)
                    continue

                added = 0
                finished = True
                random.Random(key).shuffle(items)  # not always the top search results
                for it in items:
                    if added >= per_search:
                        break
                    url = it["datasheet_url"]
                    if not url or not it["part_number"]:
                        continue
                    if (it["manufacturer"], it["part_number"]) in store.seen_parts:
                        continue
                    if url in store.seen_urls:
                        continue  # same datasheet shared by many part numbers
                    data = fetch_pdf(url, dl_session)
                    if data is None:
                        failures += 1
                        continue
                    it["search_keyword"] = kw
                    it["downloaded_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                    if store.add(it, data):
                        added += 1
                    time.sleep(args.delay)
                    if stop_reason() or group_full(group):
                        finished = added >= per_search
                        break
                if finished:
                    store.state[key] = True
                store.save_state()
                print(f"[{prov.name}] '{kw}' p{page}: +{added} "
                      f"(total {store.count}/{args.target}, "
                      f"core {store.group_counts['core']}, "
                      f"variety {store.group_counts['variety']}, "
                      f"{store.total_bytes / 1024 ** 3:.2f} GB, "
                      f"failed downloads {failures})")
    print(f"Done. Total PDFs: {store.count} (core {store.group_counts['core']}, "
          f"variety {store.group_counts['variety']}). If this is below the target, "
          f"raise --pages-per-keyword or --per-search.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", type=int, default=300, help="number of unique PDFs to collect")
    ap.add_argument("--out", default=str(SCRIPT_DIR / "datasheet_dataset"),
                    help="output folder")
    ap.add_argument("--pages-per-keyword", type=int, default=6,
                    help="pages of 50 results per keyword (raise it if you run out)")
    # Mouser's datasheet links point to mouser.com, which returned a web page
    # instead of the PDF to this script, so Mouser is off by default.
    ap.add_argument("--providers", default="digikey",
                    help="comma-separated: digikey,mouser")
    ap.add_argument("--per-search", type=int, default=0,
                    help="max new PDFs from one page of results (default: set from --target)")
    ap.add_argument("--variety-share", type=float, default=0.25,
                    help="share of PDFs that are not ICs or semiconductors")
    ap.add_argument("--max-gb", type=float, default=20,
                    help="stop when the PDFs take up this many GB")
    ap.add_argument("--delay", type=float, default=0.5,
                    help="seconds to wait between PDF downloads")
    run(ap.parse_args())

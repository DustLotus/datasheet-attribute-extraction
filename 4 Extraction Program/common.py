"""Shared output format and run log (time plan task 2.2). Every approach uses these functions.

    from common import Answer, write_predictions, log_run, ids_for_split

An approach returns, per datasheet, a dict  attribute -> Answer(value, page, evidence).
write_predictions() writes the JSON-lines file that score.py reads.
log_run() adds one row to 5 Results and Analysis/run_log.csv after scoring.
"""
import csv, datetime, json
from dataclasses import dataclass, asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "5 Results and Analysis"
RUNS = RESULTS / "runs"
RUN_LOG = RESULTS / "run_log.csv"
SPLIT_CSV = HERE.parent / "3 Data and Labelling" / "labelling_set" / "labelling_set.csv"

ATTRS = ["component_name", "part_number", "voltage", "pin_count", "package_type", "temperature_range"]
NOT_STATED = "NOT_STATED"


@dataclass
class Answer:
    value: str = NOT_STATED
    page: int | None = None
    evidence: str = ""        # the text the value was taken from, for error analysis


def ids_for_split(split):
    """IDs of the labelled files in 'dev', 'test' or 'all'."""
    with open(SPLIT_CSV, encoding="utf-8-sig") as f:
        return [r["id"] for r in csv.DictReader(f) if split == "all" or r["split"] == split]


def targets():
    """Target part number per labelled file. Since 28 Nov 2026 every approach gets the PDF and this number,
    because a datasheet often covers a whole family of parts and the user knows which part they mean."""
    with open(SPLIT_CSV, encoding="utf-8-sig") as f:
        return {r["id"]: r["part_number"] for r in csv.DictReader(f)}


def write_predictions(path, approach, results):
    """results: list of (id, {attr: Answer}, seconds, cost_usd)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for doc_id, answers, secs, cost in results:
            rec = {"id": doc_id, "approach": approach, "seconds": round(secs, 3), "cost_usd": cost,
                   "attributes": {a: asdict(answers.get(a, Answer())) for a in ATTRS}}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def log_run(approach, version, split, predictions, scores, note=""):
    """Append one row to the run log."""
    RESULTS.mkdir(exist_ok=True)
    new = not RUN_LOG.exists()
    with open(RUN_LOG, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "approach", "version", "split", "precision", "recall", "f1",
                        "name_f1", "seconds_per_doc", "cost_per_doc_usd", "predictions", "note"])
        w.writerow([datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), approach, version, split,
                    f"{scores['precision']:.3f}", f"{scores['recall']:.3f}", f"{scores['overall_f1']:.3f}",
                    f"{scores.get('name_f1', 0):.3f}", f"{scores.get('seconds', 0):.3f}",
                    f"{scores.get('cost', 0):.4f}", Path(predictions).name, note])

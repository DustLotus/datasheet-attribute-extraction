"""Checks that the scorer gives the expected results. Run: python test_score.py"""
import json, tempfile
from pathlib import Path
import score

labels = score.load_labels()


def run(preds_by_key):
    recs = {}
    for (lid, attr), v in preds_by_key.items():
        recs.setdefault(lid, {"id": lid, "attributes": {}})["attributes"][attr] = {"value": v}
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
        f.write("\n".join(json.dumps(r) for r in recs.values()))
    preds, _ = score.load_predictions(f.name)
    Path(f.name).unlink()
    return score.score(labels, preds)[0]


# 1. Perfect answers: the label values themselves -> F1 = 1 on every attribute
perfect = {k: v["value"] for k, v in labels.items()}
c = run(perfect)
for a in score.ATTRS:
    assert score.prf(c[a])[2] in (1.0, 0.0) and c[a]["wrong value"] == 0 and c[a]["invented"] == 0, a
assert score.prf(c["voltage"])[2] == 1.0

# 2. No answers at all -> recall 0, but NOT_STATED / NOT_APPLICABLE labels count as correct abstentions
c = run({})
assert all(c[a]["correct"] == 0 for a in score.ATTRS)
assert sum(c[a]["correct abstention"] for a in score.ATTRS) > 0

# 3. Inventing a value where the label is NOT_STATED counts as invented
k = next(k for k, v in labels.items() if v["value"] == "NOT_STATED" and v.get("unsure") != "yes")
c = run({k: "42 V"})
assert c[k[1]]["invented"] == 1

# 4. Format variations still match
assert score.matches("temperature_range", "-40°C to +85°C", "-40 to 85 °C", None)
assert score.matches("voltage", "1.7V - 3.6V", "1.7 to 3.6 V", None)
assert not score.matches("voltage", "1.7 to 3.6 V", "250 VAC", None)
assert score.matches("pin_count", "64 pins", "64", None)
assert score.matches("part_number", "noix1sf012kb-lti", "NOIX1SF012KBLTI", None)
assert score.matches("part_number", "BAT54VV,115", "BAT54VV", "BAT54VV,115")
assert not score.matches("part_number", "BAT54", "BAT54VV", None)
assert score.matches("component_name", "N-channel power MOSFET", "N-channel MOSFET", None)
assert not score.matches("component_name", "LDO regulator", "N-channel MOSFET", None)
assert score.matches("temperature_range", "max 175 °C", "max 175 °C", None)
assert not score.matches("temperature_range", "-55 to 175 °C", "max 175 °C", None)
assert score.matches("package_type", "8-lead SOT-23", "SOT-23-8", None)
assert score.matches("package_type", "5-lead TO-220", "TO-220-5", None)
assert score.matches("package_type", "8-SOP (200mil)", "SOP-8 (200 mil)", None)
assert score.matches("package_type", "64-LQFP", "LQFP64", None)
assert score.matches("package_type", "0402", "0402", None)
assert not score.matches("package_type", "SOIC", "SOIC-16", None)
assert not score.matches("package_type", "SOT-23-5", "SOT-23-8", None)
assert not score.matches("package_type", "TSSOP", "SOIC-16", None)
print("all scorer checks passed")

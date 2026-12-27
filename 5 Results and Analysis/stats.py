"""Statistics for report sections 6.1 and 6.2, computed from the saved test answers.

No approach is run and no model is called: the script only scores the answers in runs/ with
score.py, so the frozen test set is not used again.

    py -3 stats.py

Prints the overall F1 (component name left out) of A5, B2 and C2 on the 35 test files, a bootstrap
95% interval for each difference (files drawn at random with repeats, 10,000 times, fixed seed),
and the exact McNemar test for C against B on the values where one was right and the other not.
Then the measures of section 6.2: accuracy (share of all scored values handled correctly, counting
a correct NOT_STATED or NOT_APPLICABLE), datasheets with every scored value right, and the number
of wrong, missed and invented values.
"""
import random
import sys
from collections import Counter, defaultdict
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "4 Extraction Program"))
import score  # noqa: E402

RUNS = {"A": "approach_a_A5_test.jsonl", "B": "approach_b_B2_test.jsonl", "C": "approach_c_C2_test.jsonl"}
DRAWS = 10_000
SEED = 1


def outcomes(labels, path):
    preds, _ = score.load_predictions(HERE / "runs" / path)
    _, detail = score.score(labels, preds)
    per = defaultdict(list)
    for d in detail:
        if d["attribute"] in score.MAIN and not d["outcome"].startswith("skipped"):
            per[d["id"]].append(d)
    return per


def f1(per, files):
    cnt = Counter(d["outcome"] for i in files for d in per[i])
    return score.prf(cnt)[2]


RIGHT = ("correct", "correct abstention")


def accuracy(per, files):
    out = [d["outcome"] in RIGHT for i in files for d in per[i]]
    return sum(out) / len(out)


def all_right(per, files):
    return sum(all(d["outcome"] in RIGHT for d in per[i]) for i in files) / len(files)


def other_measures(per, files):
    print("\nother measures (component name left out)")
    for ap in per:
        cnt = Counter(d["outcome"] for i in files for d in per[ap][i])
        p, r, f = score.prf(cnt)
        print(f"  {ap}: precision {p:.3f}  recall {r:.3f}  F1 {f:.3f}  accuracy {accuracy(per[ap], files):.3f}"
              f" ({cnt['correct'] + cnt['correct abstention']} of {sum(cnt.values())})"
              f"  all values right {round(all_right(per[ap], files) * len(files))} of {len(files)}"
              f"  wrong {cnt['wrong value']}  missed {cnt['missed']}  invented {cnt['invented']}")
    for name, fn in (("accuracy", accuracy), ("all values right", all_right)):
        rng = random.Random(SEED)
        draws = [[rng.choice(files) for _ in files] for _ in range(DRAWS)]
        for ap in per:
            v = sorted(fn(per[ap], s) for s in draws)
            print(f"  {name} {ap}: 95% interval {v[int(0.025 * DRAWS)]:.3f} to {v[int(0.975 * DRAWS) - 1]:.3f}")
        for a, b in [("B", "A"), ("C", "A"), ("C", "B")]:
            v = sorted(fn(per[a], s) - fn(per[b], s) for s in draws)
            print(f"  {name} {a} - {b}: 95% interval {v[int(0.025 * DRAWS)]:+.3f} to {v[int(0.975 * DRAWS) - 1]:+.3f}")


def main():
    labels = score.load_labels("test")
    per = {ap: outcomes(labels, path) for ap, path in RUNS.items()}
    files = sorted(per["A"])
    print(f"test files: {len(files)}")
    for ap in per:
        print(f"  {ap}: F1 {f1(per[ap], files):.3f}")

    rng = random.Random(SEED)
    print(f"\nbootstrap, {DRAWS:,} draws of {len(files)} files")
    for a, b in [("B", "A"), ("C", "A"), ("C", "B")]:
        diffs = []
        for _ in range(DRAWS):
            sample = [rng.choice(files) for _ in files]
            diffs.append(f1(per[a], sample) - f1(per[b], sample))
        diffs.sort()
        lo, hi = diffs[int(0.025 * DRAWS)], diffs[int(0.975 * DRAWS) - 1]
        print(f"  {a} - {b}: {f1(per[a], files) - f1(per[b], files):+.3f}   95% interval {lo:+.3f} to {hi:+.3f}")

    right = {ap: {(d["id"], d["attribute"]): d["outcome"] == "correct" for i in files for d in per[ap][i]} for ap in ("B", "C")}
    c_only = sum(1 for k, ok in right["C"].items() if ok and not right["B"].get(k))
    b_only = sum(1 for k, ok in right["B"].items() if ok and not right["C"].get(k))
    n, k = c_only + b_only, min(c_only, b_only)
    p = min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0
    print(f"\nexact McNemar, C against B: C right and B not {c_only}, B right and C not {b_only}, p = {p:.4f}")

    other_measures(per, files)


if __name__ == "__main__":
    main()

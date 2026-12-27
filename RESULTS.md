# Results

Precision / recall / F1. Component name is scored with a relaxed match and left out of the overall scores.
Made from the saved answers in `5 Results and Analysis/runs`. More measures: `py -3 stats.py` in `5 Results and Analysis`.

## Test set (35 datasheets)

| Attribute | A: Text + rules (A5) | B: Text + LLM (B2) | C: Vision model (C2) |
|---|---|---|---|
| Component name | 0.61 / 0.54 / 0.58 | 0.88 / 0.80 / 0.84 | 0.94 / 0.89 / 0.91 |
| Part number | 0.90 / 0.85 / 0.88 | 0.94 / 0.91 / 0.92 | 0.94 / 0.94 / 0.94 |
| Voltage | 0.50 / 0.40 / 0.44 | 0.79 / 0.77 / 0.78 | 0.83 / 0.80 / 0.81 |
| Pin count | 0.85 / 0.68 / 0.76 | 1.00 / 0.88 / 0.94 | 1.00 / 0.96 / 0.98 |
| Package type | 0.68 / 0.65 / 0.67 | 0.92 / 0.88 / 0.90 | 0.92 / 0.88 / 0.90 |
| Temperature range | 0.88 / 0.66 / 0.75 | 0.97 / 0.91 / 0.94 | 0.97 / 0.94 / 0.95 |
| Overall (without name) | 0.77 / 0.65 / 0.70 | 0.92 / 0.87 / 0.89 | 0.93 / 0.90 / 0.92 |
| Overall without part number | 0.72 / 0.59 / 0.65 | 0.92 / 0.86 / 0.89 | 0.93 / 0.89 / 0.91 |

## Development set (15 datasheets)

| Attribute | A: Text + rules (A5) | B: Text + LLM (B2) | C: Vision model (C2) |
|---|---|---|---|
| Component name | 0.64 / 0.60 / 0.62 | 0.93 / 0.87 / 0.90 | 1.00 / 1.00 / 1.00 |
| Part number | 1.00 / 0.92 / 0.96 | 1.00 / 0.92 / 0.96 | 1.00 / 1.00 / 1.00 |
| Voltage | 0.89 / 0.73 / 0.80 | 1.00 / 0.91 / 0.95 | 1.00 / 1.00 / 1.00 |
| Pin count | 1.00 / 0.90 / 0.95 | 1.00 / 0.90 / 0.95 | 1.00 / 1.00 / 1.00 |
| Package type | 0.82 / 0.82 / 0.82 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| Temperature range | 1.00 / 0.92 / 0.96 | 1.00 / 0.85 / 0.92 | 1.00 / 0.92 / 0.96 |
| Overall (without name) | 0.94 / 0.86 / 0.90 | 1.00 / 0.91 / 0.95 | 1.00 / 0.98 / 0.99 |
| Overall without part number | 0.93 / 0.84 / 0.88 | 1.00 / 0.91 / 0.95 | 1.00 / 0.98 / 0.99 |

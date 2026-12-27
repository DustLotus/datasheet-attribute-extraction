# Extraction program

The code that reads the datasheets, extracts the six attributes and scores the results (time plan phases 2 to 8).

| File | What it is | Status |
|---|---|---|
| `loader.py` | Input loader (task 2.1). Reads a PDF page by page, removes annotations, sorts each page into text / drawing / image / blank, gives the text and page images. | Done |
| `score.py` | The scorer (task 2.3). Compares a predictions file with `labels.xlsx`. | Done |
| `common.py` | Shared output format and run log (task 2.2). Every approach writes its answers through it. | Done |
| `approach_a.py` | Approach A: text + rules (phase 3). Keywords and regular expressions, no model. Version A5, development-set F1 0.90 (after rule D12). | Test run done 30 Nov: F1 0.70 |
| `test_loader.py`, `test_score.py` | Checks. Run them after any change. | Pass |
| `cache/` | Saved loader results, so files load instantly the second time. Safe to delete. | |
| `demo_ai_prelabels_vs_hand.jsonl`, `demo_details.csv` | Example: the AI labels scored against the hand labels. | |
| `llm.py` | Shared code for approaches B and C: page selection (at most 8 pages, the same for B and C), the prompt (a short form of the labelling rules), the Gemini call with a JSON schema, retries, cost and a cache in `cache/llm`. Refuses Bojay's files, except the two drawings of the case study. | Built 30 Nov; model pinned: gemini-3.8-flash; needs prepaid Google credits |
| `approach_b.py` | Approach B: the selected pages as text, given to Gemini Flash. Version B2, development-set F1 0.95. | Test run done 30 Nov: F1 0.89 |
| `approach_c.py` | Approach C: the same pages as images (110 dpi), given to the same model. Version C2, development-set F1 0.99. | Test run done 30 Nov: F1 0.92 |
| `web_app.py`, `Start web page.bat` | The web page (report 5.4), built with Streamlit. Tab 1: upload a PDF, type the part number, run C (Gemini, after the user confirms the file is public) or A (offline); shows the six values with page and evidence, boxes on the source pages, and saves CSV or JSON. Tab 2: the saved answers of A5, B2 and C2 for the 50 labelled files next to the labels, scored by `score.py`; nothing is run again. Answers only on this computer (localhost). | Done 2 Dec |
| `uploads/` | Files uploaded in the web page. Kept on this computer only; `llm.py` allows them, but refuses a file identical to a Bojay file that may not be sent. | |

Results go to `5 Results and Analysis`: `runs/` holds every predictions file and its row-by-row details, and `run_log.csv` has one line per run (date, approach, version, split, scores).

```
py -3 approach_a.py --split dev        run approach A on the 15 development files and score it
py -3 approach_a.py L06 --explain      answers for one file, with the text each came from
```

```
py -3 llm.py --models                    list the Gemini Flash models the key can use
py -3 llm.py --pages                     check the page selection against the dev label pages
py -3 approach_b.py --split dev --dry-run   pages and text size, no API call
py -3 approach_b.py --split dev          run B on the 15 development files, score and log it
py -3 approach_c.py --split dev          the same for C
```

```
double-click "Start web page.bat"        the web page opens in the browser; close the black window to stop it
py -3 -m streamlit run web_app.py        the same from a terminal (needs: py -3 -m pip install streamlit)
```

No approach may be run on the test set until all approaches are tuned (time plan phase 6). B and C refuse it without `--phase-6`. The test labels were frozen on 30 Nov (`labelling_set/test_set_frozen.json`); the scorer warns if they change after that.

## Run

```
py -3 loader.py L06                  summary of one labelled file (or give a PDF path)
py -3 loader.py L06 --page 12        text of one page
py -3 loader.py --all --csv "../5 Results and Analysis/page_check_labelling_set.csv"
py -3 score.py predictions.jsonl --split test --csv details.csv
py -3 test_loader.py
py -3 test_score.py
```

## Page kinds (loader)

| Kind | Rule | Text comes from | In the 50 labelled files |
|---|---|---|---|
| text | 50 or more characters, not a drawing | text layer | 1,387 pages |
| drawing | 50 or more characters, at least 500 vector operations and 3 per character | text layer; good page for the vision model | 27 pages |
| image | under 50 characters, not blank | OCR (needs Tesseract), or the vision model | 9 pages |
| blank | under 50 characters, under 50 vector operations, under 10% images | nothing | 8 pages |

Annotations (notes added on top of a page) are removed first. Without this, Bojay's notes made a drawing page look like a text page.

**OCR:** Tesseract was never installed, so OCR was not used in any run (report 4.2 and 7.3). Image pages give no text to approaches A and B, and only the vision model (C) can read them. To install it, use the Windows installer from the Tesseract project (UB Mannheim build), then run `py -3 -m pip install --user pytesseract pillow`. The loader finds it automatically.

## Predictions format (scorer)

One JSON object per line, one line per datasheet. Every approach must write this format:

```
{"id": "L06", "approach": "A", "seconds": 1.2, "cost_usd": 0.0,
 "attributes": {"component_name": {"value": "Arm Cortex-M0+ MCU", "page": 1},
                "part_number": {"value": "STM32G071RBT6", "page": 134},
                "voltage": {"value": "1.7 to 3.6 V", "page": 12},
                "pin_count": {"value": "64", "page": 134},
                "package_type": {"value": "LQFP64", "page": 1},
                "temperature_range": {"value": "NOT_STATED"}}}
```

Scoring: a value matching the label or an `also_correct` answer is correct (case, spaces, dashes and number format ignored). A value where the label is NOT_STATED or NOT_APPLICABLE counts as **invented**. Labels marked `unsure = yes` are left out. Component name uses a relaxed word-overlap match and is reported apart from the overall score.

# Automated Component Attribute Extraction from Electronic Datasheets

Code and data for the diploma project (Afgangsprojekt, Software Technology) of Xinyu Zhang, University of Southern Denmark, January 2027.

The program reads six attributes from a datasheet PDF: component name, part number, voltage, pin count, package type and operating temperature range. Three approaches are compared on the same labels.

| Approach | Input | F1 on the test set |
|---|---|---|
| A | text + hand-written rules | 0.70 |
| B | text + Gemini 3.8 Flash | 0.89 |
| C | page images + Gemini 3.8 Flash | 0.92 |

## Contents

| Path | What it is |
|---|---|
| `RESULTS.md` | Precision, recall and F1 per attribute, for the test and the development set |
| `PROMPT.md` | The prompt of approaches B and C |
| `DATASHEETS.md` | The 50 labelled datasheets |
| `3 Data and Labelling` | Collection and selection scripts, the label checker, the labelling rules and the labels (`labelling_set/labels.xlsx`) |
| `4 Extraction Program` | The loader, the three approaches, the scorer and the web page. Its README explains each file |
| `5 Results and Analysis` | The run log, every answer on the 50 datasheets (`runs`) and the statistics script |

## Check the results

This needs no datasheets, no API key and no model call. It scores the saved answers.

```
py -3 -m pip install openpyxl
cd "5 Results and Analysis"
py -3 stats.py
```

## Run the program on a datasheet

```
py -3 -m pip install -r requirements.txt
cd "4 Extraction Program"
py -3 -m streamlit run web_app.py
```

Approach A works offline. Approaches B and C need a Gemini API key. Copy `3 Data and Labelling/.env.example` to `.env` in the same folder and fill in the key. They send up to 8 pages of the PDF to Google.

## Not included

- API keys.
- The datasheet PDFs. They belong to the manufacturers and can be downloaded from them. Runs on the labelled set expect them in `3 Data and Labelling/labelling_set/pdfs`, with the file names in `labelling_set.csv`.
- Part data from the Digi-Key API, because its terms do not allow passing it on.
- The two company drawings of the case study, and the script and answers for them.

The code was written with the help of Claude Code. The report describes how generative AI was used.

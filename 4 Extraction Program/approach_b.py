"""Approach B: the datasheet pages as extracted text, given to an LLM (see llm.py).

Usage:
    py -3 approach_b.py L06                one file
    py -3 approach_b.py --split dev        the 15 development files, scored and logged
    py -3 approach_b.py --split dev --dry-run   no API call: selected pages only
    py -3 approach_b.py --split test --phase-6  the single test run (time plan phase 6)
"""
import llm

VERSION = "B2"

if __name__ == "__main__":
    llm.run("B", "text", VERSION)

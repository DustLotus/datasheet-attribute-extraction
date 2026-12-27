"""Approach C: the datasheet pages as page images, given to an LLM (see llm.py).

Usage:
    py -3 approach_c.py L06                one file
    py -3 approach_c.py --split dev        the 15 development files, scored and logged
    py -3 approach_c.py --split dev --dry-run   no API call: selected pages only
    py -3 approach_c.py --split test --phase-6  the single test run (time plan phase 6)
"""
import llm

VERSION = "C2"

if __name__ == "__main__":
    llm.run("C", "image", VERSION)

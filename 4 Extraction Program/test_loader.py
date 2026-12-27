"""Checks that the loader sorts known pages correctly. Run: py -3 test_loader.py"""
import loader

assert loader.classify(1000, 50, 0) == "text"
assert loader.classify(68, 2769, 0) == "drawing"       # L03 p78, package outline
assert loader.classify(0, 4531, 0) == "image"          # L45, drawing with text stored as lines
assert loader.classify(30, 14, 0) == "blank"           # L04 'intentionally left blank' pages

d = loader.load("L03")
assert len(d.pages) == 81 and d.pages_of_kind("drawing") == [74, 75, 76, 77, 78, 79]
assert "MX25V1635FM2I" in d.text(pages=[72])           # ordering table read from the text layer

d = loader.load("L45")
assert d.pages[0].kind == "image" and d.image(1, dpi=50)[:4] == b"\x89PNG"

d = loader.load("L04")
assert d.pages[11].kind == "blank"

d = loader.load("L49")                                 # full-width characters survive extraction
assert "ＳＫＲＫＡＨＥ０２０" in d.text(pages=[1])
print("all loader checks passed")

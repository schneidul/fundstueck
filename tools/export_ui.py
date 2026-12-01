#!/usr/bin/env python3
"""Schreibt die gemeinsame Oberfläche (index.html, icon.svg, manifest.json) aus web/fundstueck.py in einen Ordner."""
import os, sys, importlib.util
here = os.path.dirname(os.path.abspath(__file__))
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
os.environ.setdefault("HOME", out)
spec = importlib.util.spec_from_file_location("fundstueck", os.path.join(here, "..", "web", "fundstueck.py"))
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)
open(os.path.join(out, "index.html"), "w", encoding="utf-8").write(f.APP_HTML)
open(os.path.join(out, "icon.svg"), "w", encoding="utf-8").write(f.ICON_SVG)
open(os.path.join(out, "manifest.json"), "w", encoding="utf-8").write(f.MANIFEST)
print("UI exportiert nach", out)

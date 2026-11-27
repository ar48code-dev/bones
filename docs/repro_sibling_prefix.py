"""Reproduces the scope-check flaw in _reference/core.py found by Kiro's review (string-prefix test).  Run: python docs/repro_sibling_prefix.py"""
import os, sys, tempfile, shutil
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "_reference"))
from core import Engine
tmp = tempfile.mkdtemp(); root = os.path.join(tmp, "tree"); sib = os.path.join(tmp, "tree2"); os.mkdir(root); os.mkdir(sib)
eng = Engine(root, os.path.join(tmp, "vault"))
try: eng.apply({"op": "mkdir", "path": "../tree2/evil"}); print("BUG: accepted an action outside the scope; sibling now contains", os.listdir(sib))
except ValueError as e: print("rejected:", e)
shutil.rmtree(tmp)

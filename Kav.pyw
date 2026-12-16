# Double-click to start Kav without a console window (uses pythonw).
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
runpy.run_module("kav", run_name="__main__")

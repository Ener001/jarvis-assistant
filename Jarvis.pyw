# Double-click to start Jarvis without a console window (uses pythonw).
import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
runpy.run_module("jarvis", run_name="__main__")

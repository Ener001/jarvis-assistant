"""Kav's tests: python -m unittest discover -s tests -t .

They use the default settings in a temporary folder, open no windows, play no sound and call no outside service.
"""
import os
import tempfile

TMP = tempfile.mkdtemp(prefix="kav-tests-")
os.environ["KAV_CONFIG"] = os.path.join(TMP, "config.yaml")          # never the real config.yaml
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
for _k in [k for k in os.environ if k.startswith("ANTHROPIC_")]:     # nothing here may spend money
    del os.environ[_k]

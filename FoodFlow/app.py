"""Совместимая точка запуска командного прототипа."""
from pathlib import Path
from runpy import run_path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
run_path(str(root / "app.py"), run_name="__main__")


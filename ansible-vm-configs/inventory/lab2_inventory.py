#!/usr/bin/env python3
"""Run the dynamic inventory generator with the lab2 topology."""

from __future__ import annotations

import os
import sys
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
os.environ["LAB_CONFIG"] = str(SCRIPT_DIR / "lab2.yml")
os.execv(
    str(SCRIPT_DIR / "lab_inventory.py"),
    [str(SCRIPT_DIR / "lab_inventory.py"), *sys.argv[1:]],
)

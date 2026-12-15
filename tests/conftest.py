"""Shared test setup: demo-mode environment, set before app.main is imported by any test module."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from argon2 import PasswordHasher

PASSWORD = "test-password-123"

os.environ.update({
    "DASH_USERNAME": "tester",
    "DASH_PASSWORD_HASH": PasswordHasher().hash(PASSWORD),
    "DASH_DEMO": "true",
    "DASH_COOKIE_SECURE": "false",
    "DASH_CONFIG": str(Path(__file__).parent / "fixtures" / "missing.yaml"),
    "DASH_NOTES_DIR": str(Path(__file__).parent / "fixtures" / "notes"),
    "DASH_DATA_DIR": tempfile.mkdtemp(prefix="labsight-test-"),
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

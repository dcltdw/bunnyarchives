"""Settings for bunnyarchives."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.environ.get("BUNNY_DATA_DIR") or BASE_DIR / "data")

DATABASES = {
    "default": {
        "ENGINE": "cipherdb",
        "NAME": str(DATA_DIR / "bunnyarchives.sqlite3"),
        "OPTIONS": {
            # The key's name, never the key.
            "key_name": "database",
            # A transaction takes the write lock as it starts, so two saves can't both
            # read before either writes.
            "transaction_mode": "IMMEDIATE",
        },
    }
}

USE_TZ = True
TIME_ZONE = "UTC"

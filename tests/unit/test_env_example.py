"""The example file names every setting the API reads, and nothing else."""

import re
from pathlib import Path

from app.core.config import Settings

EXAMPLE = Path(__file__).parents[2] / ".env.example"


def test_the_example_file_matches_the_settings():
    # Optional settings are written commented out: "# NAME=default".
    named = set(re.findall(r"^(?:# )?([A-Z][A-Z0-9_]+)=", EXAMPLE.read_text(), re.MULTILINE))

    assert named == {name.upper() for name in Settings.model_fields}

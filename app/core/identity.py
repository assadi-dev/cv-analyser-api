"""What the API calls itself. Its version comes from pyproject.toml, declared there only."""

import tomllib
from pathlib import Path

_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"

PRODUCT_NAME = "MatchCV"
APP_NAME = f"{PRODUCT_NAME} API"
APP_VERSION: str = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]

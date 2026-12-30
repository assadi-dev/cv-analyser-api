import tomllib
from pathlib import Path

from app.main import app

ROOT = Path(__file__).resolve().parents[2]


def test_the_api_is_named_after_the_product():
    assert app.title == "MatchCV API"


def test_the_api_announces_the_version_of_pyproject():
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

    assert app.version == declared

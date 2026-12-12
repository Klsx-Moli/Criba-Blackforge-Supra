"""Install metadata must not advertise interpreters that cannot import CRIBA."""
import tomllib
from pathlib import Path

from packaging.specifiers import SpecifierSet


def test_python_metadata_agrees_with_runtime_stdlib_floor():
    root = Path(__file__).resolve().parents[2]
    with (root / "pyproject.toml").open("rb") as stream:
        project_python = tomllib.load(stream)["project"]["requires-python"]
    with (root / "uv.lock").open("rb") as stream:
        lock_python = tomllib.load(stream)["requires-python"]
    # criba.version imports tomllib and criba.inventar imports datetime.UTC.
    for requirement in (project_python, lock_python):
        supported = SpecifierSet(requirement)
        assert "3.10.0" not in supported and "3.10.99" not in supported
        assert "3.11.0" in supported
    assert SpecifierSet(project_python) == SpecifierSet(lock_python)

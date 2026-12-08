"""Within the package, modules name each other relatively."""

import re
from pathlib import Path

PACKAGE = Path(__file__).parent.parent / "duplex_voice"
ABSOLUTE = re.compile(r"^\s*(from|import)\s+duplex_voice\b", re.MULTILINE)


def test_the_package_imports_itself_relatively():
    named = [str(path.relative_to(PACKAGE)) for path in PACKAGE.rglob("*.py") if ABSOLUTE.search(path.read_text())]
    assert not named, f"import relatively (from . import x) in: {named}"

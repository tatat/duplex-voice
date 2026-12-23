import json
import tempfile

import pytest

from duplex_voice import character, pages


@pytest.fixture(autouse=True)
def nobody_moves_the_creature(monkeypatch):
    """The fast model is not asked what the creature should do on what was said, unless a test says what it answers."""

    async def direct(turns, definition):
        return None

    monkeypatch.setattr(character, "direct", direct)


_kept = tempfile.TemporaryDirectory()


def shelf() -> pages.Shelf:
    """Somewhere of its own to keep a conversation's pages (each begins with a copy of the app's)."""
    return pages.Shelf(tempfile.mkdtemp(dir=_kept.name), "http://127.0.0.1:9")


def room() -> pages.Page:
    """The app's own page, as one shown."""
    return pages.Page("http://127.0.0.1:9/r/1/index.html", pages.definition(json.loads((pages.START / "definition.json").read_text())))


# A Runtime's arguments: its pages are kept in a bucket, which something else gives out.
RUNTIME = ["--sonic", "--runtime", "--pages", "s3://a-bucket/pages", "--pages-origin", "https://pages.test"]

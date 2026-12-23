import pytest

from duplex_voice import character


@pytest.fixture(autouse=True)
def nobody_moves_the_creature(monkeypatch):
    """The fast model is not asked what the creature should do on what was said, unless a test says what it answers."""

    async def direct(turns, definition):
        return None

    monkeypatch.setattr(character, "direct", direct)

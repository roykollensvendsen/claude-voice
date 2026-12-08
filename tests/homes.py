"""The one way a test points the home folder at a test folder.

Linux and macOS find `~` through HOME, Windows through USERPROFILE. A test that sets HOME alone
passes here and reads or writes the real home on Windows, so both are set together.
tests/test_home_fixture.py refuses HOME set anywhere else.
"""

from pathlib import Path


def point_home(monkeypatch, folder: Path) -> Path:
    """Make `folder` the home folder on every system for the rest of the test, and return it."""
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    return folder

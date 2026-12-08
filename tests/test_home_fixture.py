"""Tests point the home folder at a test folder only through the shared `point_home` helper.

Linux and macOS find `~` through HOME, Windows through USERPROFILE. A test that sets HOME alone
works here and writes into the real home on Windows, so the helper sets both.
"""

import ast
import os
from pathlib import Path

from homes import point_home

TESTS = Path(__file__).parent
ALLOWED = ("homes.py", "point_home")


def _sets_home(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "setenv"
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "HOME"
    )


def _home_settings(path: Path) -> list[tuple[str, int]]:
    """Each (enclosing function, line) where the file sets HOME."""
    found: list[tuple[str, int]] = []

    def walk(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else owner
            if isinstance(child, ast.Call) and _sets_home(child):
                found.append((owner, child.lineno))
            walk(child, name)

    walk(ast.parse(path.read_text(encoding="utf-8")), "")
    return found


def test_no_test_sets_the_home_folder_except_through_point_home():
    stray = [
        f"{path.name}:{line}"
        for path in sorted(TESTS.glob("*.py"))
        for owner, line in _home_settings(path)
        if (path.name, owner) != ALLOWED
    ]
    assert not stray, f"set the home folder with homes.point_home, which sets USERPROFILE too: {stray}"


def test_point_home_points_both_names_at_the_folder(monkeypatch, tmp_path):
    assert point_home(monkeypatch, tmp_path / "h") == tmp_path / "h"
    assert os.environ["HOME"] == os.environ["USERPROFILE"] == str(tmp_path / "h")

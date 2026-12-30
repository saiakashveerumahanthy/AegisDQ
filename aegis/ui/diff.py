"""Lines up two versions of a file, so the page can show them next to each other."""

from difflib import SequenceMatcher


def side_by_side(before: str, after: str) -> list[list]:
    """Rows of [old line, new line, changed?]. A side that has no line there is None."""
    old, new, rows = before.splitlines(), after.splitlines(), []
    for kind, a1, a2, b1, b2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        for i in range(max(a2 - a1, b2 - b1)):
            rows.append([old[a1 + i] if a1 + i < a2 else None, new[b1 + i] if b1 + i < b2 else None, kind != "equal"])
    return rows

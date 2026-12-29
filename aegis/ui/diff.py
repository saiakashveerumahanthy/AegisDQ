"""Draws two versions of a file next to each other, with changed lines coloured."""

from difflib import SequenceMatcher
from html import escape

STYLE = """<style>
.aegis-diff {width:100%; border-collapse:collapse; font-family:monospace; font-size:13px; table-layout:fixed}
.aegis-diff td, .aegis-diff th {padding:1px 8px; white-space:pre-wrap; word-break:break-word; vertical-align:top; border:none; text-align:left}
.aegis-diff .removed {background:rgba(220,50,50,.22)} .aegis-diff .added {background:rgba(40,160,70,.22)}
</style>"""


def side_by_side(before: str, after: str) -> str:
    old, new, rows = before.splitlines(), after.splitlines(), []
    for kind, a1, a2, b1, b2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        for i in range(max(a2 - a1, b2 - b1)):
            left = old[a1 + i] if a1 + i < a2 else None
            right = new[b1 + i] if b1 + i < b2 else None
            cells = [f'<td{f" class={chr(34)}{css}{chr(34)}" if kind != "equal" and text is not None else ""}>{escape(text or "") or "&nbsp;"}</td>'
                     for text, css in ((left, "removed"), (right, "added"))]
            rows.append(f"<tr>{''.join(cells)}</tr>")
    return f'{STYLE}<table class="aegis-diff"><tr><th>Before</th><th>After</th></tr>{"".join(rows)}</table>'

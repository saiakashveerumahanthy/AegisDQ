"""Three read-only MCP tools the agent uses to look at the pipeline. None of them can change data."""

import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import duckdb
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from aegis import warehouse
from aegis.config import Settings
from aegis.lake import open_lake

PERSONAL_COLUMNS = {"first_name", "last_name", "email"}
HIDDEN = "(hidden)"
MAX_ROWS = 20
SCHEMAS = ("raw", "staging", "marts")


class Tools:
    def __init__(self, settings: Settings):
        self.settings = settings

    @contextmanager
    def _open(self, snapshot: str):
        """Work on a private copy, so a tool can never block or change the real warehouse."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            copy = Path(folder) / "warehouse.duckdb"
            if snapshot == "last_good":
                if not warehouse.fetch_last_good(open_lake(self.settings.lake_url, self.settings), copy):
                    raise ValueError("There is no last good snapshot yet")
            else:
                warehouse.clone(self.settings.warehouse_path, copy)
            with warehouse.connect(copy, read_only=True) as con:
                yield con

    @staticmethod
    def _split(con: duckdb.DuckDBPyConnection, table: str) -> tuple[str, str]:
        """Accept only tables that really exist, which also blocks SQL hidden in the name."""
        schema, _, name = table.partition(".")
        if schema not in SCHEMAS or not warehouse.columns(con, schema, name):
            raise ValueError(f"Unknown table: {table!r}")
        return schema, name

    def get_dbt_lineage(self, model: str) -> dict[str, Any]:
        """Show what a dbt model reads from, what depends on it, and which tests guard it."""
        manifest = json.loads((self.settings.home / "manifest" / "manifest.json").read_text("utf-8"))
        nodes, wanted = manifest["nodes"], f"model.aegis_shop.{model}"
        if wanted not in nodes:
            raise ValueError(f"Unknown model: {model!r}")

        def label(key: str) -> str:
            if key in manifest["sources"]:
                source = manifest["sources"][key]
                return f"{source['source_name']}.{source['name']}"
            return nodes[key]["name"]

        dependents = [n for n in nodes.values() if wanted in n["depends_on"]["nodes"]]
        return {
            "model": model,
            "parents": sorted(label(p) for p in nodes[wanted]["depends_on"]["nodes"]),
            "children": sorted(n["name"] for n in dependents if n["resource_type"] == "model"),
            "tests": sorted(n["name"] for n in dependents if n["resource_type"] == "test"),
        }

    def inspect_schema(self, table: str) -> dict[str, Any]:
        """List a table's columns now and in the last good run, and what changed in between."""
        with self._open("current") as con:
            schema, name = self._split(con, table)
            now = warehouse.columns(con, schema, name)
        try:
            with self._open("last_good") as con:
                before = warehouse.columns(con, schema, name)
        except ValueError:
            before = {}
        return {
            "table": table, "columns": now, "last_good_columns": before,
            "removed": [c for c in before if c not in now],
            "added": [c for c in now if before and c not in before],
            "changed_type": {c: [before[c], now[c]] for c in before if c in now and before[c] != now[c]},
        }

    def sample_rows(self, table: str, limit: int = 5, snapshot: Literal["current", "last_good"] = "current") -> dict[str, Any]:
        """Show a few rows. Names and email addresses are hidden."""
        with self._open(snapshot) as con:
            schema, name = self._split(con, table)
            cursor = con.execute(f'select * from "{schema}"."{name}" order by 1 limit ?', [max(1, min(limit, MAX_ROWS))])
            names = [c[0] for c in cursor.description]
            rows = [{n: HIDDEN if n in PERSONAL_COLUMNS else None if v is None else str(v) for n, v in zip(names, row)}
                    for row in cursor.fetchall()]
        return {"table": table, "snapshot": snapshot, "rows": rows}


def build_mcp_server(settings: Settings) -> MCPServer:
    server = MCPServer("aegisdq", instructions="Read-only tools for looking into a broken data pipeline.")
    tools = Tools(settings)
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    for function in (tools.get_dbt_lineage, tools.inspect_schema, tools.sample_rows):
        server.tool(annotations=read_only)(function)
    return server

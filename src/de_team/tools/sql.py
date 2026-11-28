"""Read-only SQL: statements are parsed with sqlglot and DuckDB is opened read_only."""

from __future__ import annotations

from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp

READ_ONLY_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Describe)
WRITE_NODES = tuple(
    getattr(exp, n) for n in ("Insert", "Update", "Delete", "Drop", "Create", "Alter", "Merge",
                              "TruncateTable", "Command", "Grant", "Copy", "Attach", "Detach")
    if hasattr(exp, n)
)

DESTRUCTIVE_KEYWORDS = ("drop", "delete", "truncate", "alter", "update", "insert", "merge", "grant",
                        "revoke", "create or replace", "copy", "attach", "detach", "vacuum")


class ReadOnlyViolation(PermissionError):
    pass


def parse_statements(sql: str, dialect: str = "duckdb") -> list[exp.Expression]:
    return [s for s in sqlglot.parse(sql, read=dialect) if s is not None]


def is_read_only(sql: str, dialect: str = "duckdb") -> bool:
    try:
        stmts = parse_statements(sql, dialect)
    except sqlglot.errors.ParseError:
        return False
    if not stmts:
        return False
    for s in stmts:
        if not isinstance(s, READ_ONLY_ROOTS):
            return False
        if any(isinstance(n, WRITE_NODES) for n in s.walk()):
            return False
    return True


def looks_destructive(sql: str) -> bool:
    """Conservative keyword scan used to flag artifacts for human approval (dbt/jinja may not parse)."""
    low = " ".join(sql.lower().split())
    return any(f"{k} " in low or low.startswith(k) for k in DESTRUCTIVE_KEYWORDS)


class ReadOnlySQL:
    def __init__(self, db_path: str | Path, max_rows: int = 200):
        self.db_path = str(db_path)
        self.max_rows = max_rows

    def query(self, sql: str) -> list[tuple]:
        if not is_read_only(sql):
            raise ReadOnlyViolation("only SELECT/DESCRIBE statements are allowed")
        if not Path(self.db_path).exists():
            raise FileNotFoundError(self.db_path)
        con = duckdb.connect(self.db_path, read_only=True)
        try:
            return con.execute(sql).fetchmany(self.max_rows)
        finally:
            con.close()

    def schema(self) -> str:
        if not Path(self.db_path).exists():
            return "(no warehouse configured)"
        con = duckdb.connect(self.db_path, read_only=True)
        try:
            rows = con.execute(
                "select table_schema, table_name, column_name, data_type from information_schema.columns "
                "order by 1, 2, ordinal_position"
            ).fetchall()
        finally:
            con.close()
        lines, cur = [], None
        for sch, tbl, col, typ in rows:
            if (sch, tbl) != cur:
                cur = (sch, tbl)
                lines.append(f"{sch}.{tbl}:")
            lines.append(f"  - {col} {typ}")
        return "\n".join(lines) or "(empty warehouse)"


def create_sample_warehouse(path: str | Path) -> None:
    """Tiny demo warehouse so the team has something real to inspect."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    try:
        con.execute("create schema if not exists raw")
        con.execute("create table if not exists raw.customers as select * from (values "
                    "(1,'Ana','Joao Pessoa','2026-01-03'),(2,'Bruno','Recife','2026-02-10'),"
                    "(3,'Carla','Fortaleza','2026-03-22')) t(id,name,city,created_at)")
        con.execute("create table if not exists raw.orders as select * from (values "
                    "(10,1,120.5,'2026-04-01'),(11,1,80.0,'2026-04-03'),(12,3,42.9,'2026-05-07')) "
                    "t(id,customer_id,amount,ordered_at)")
    finally:
        con.close()

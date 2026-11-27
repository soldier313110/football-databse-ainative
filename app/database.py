"""SQL policy and the read-only SQLite execution boundary."""
from collections import defaultdict
from contextlib import contextmanager
from functools import lru_cache
from math import isfinite
from pathlib import Path
import sqlite3
from time import monotonic

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from .config import DATA

DB = DATA / "football.db"
MAX_ROWS = 200
MAX_SQL = 12_000
QUERY_SECONDS = 2.0
POLICY_VERSION = 1

ALLOWED_FUNCTIONS = set("""
abs avg cast coalesce count cume_dist date datetime dense_rank first_value glob
 group_concat ifnull iif instr julianday lag last_value lead length like lower ltrim
 max min nth_value ntile nullif percent_rank printf rank replace round row_number
 rtrim sign strftime substr substring sum time total trim typeof unicode upper
""".split())
FORBIDDEN_NODES = {"alter", "attach", "command", "copy", "create", "delete", "detach", "drop", "insert", "into", "lock", "merge", "pragma", "transaction", "update", "use"}


class QueryError(Exception):
    def __init__(self, stage, detail):
        super().__init__(detail)
        self.stage = stage


@contextmanager
def _connection(path: Path):
    with_path = path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(with_path, uri=True, isolation_level=None, timeout=0.25)
    try:
        con.execute("PRAGMA query_only = ON")
        con.execute("PRAGMA trusted_schema = OFF")
        for name, value in {"SQL_LENGTH": 32768, "LENGTH": 262144, "COLUMN": 100, "EXPR_DEPTH": 75, "COMPOUND_SELECT": 12, "VDBE_OP": 100000, "LIKE_PATTERN_LENGTH": 256}.items():
            con.setlimit(getattr(sqlite3, "SQLITE_LIMIT_" + name), value)
        yield con
    finally:
        con.close()


@lru_cache(maxsize=2)
def schema(path: Path = DB):
    with _connection(path) as con:
        relations = con.execute("SELECT name FROM sqlite_schema WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        return {
            name: {col[1]: col[2] or "UNKNOWN" for col in con.execute('PRAGMA table_info("' + name.replace('"', '""') + '")')}
            for (name,) in relations
        }


def validate(sql: str, catalog):
    if not isinstance(sql, str) or not sql.strip() or len(sql) > MAX_SQL or "\x00" in sql:
        raise QueryError("validation", "Missing SQL or SQL exceeds the permitted size.")
    try:
        trees = [t for t in sqlglot.parse(sql, read="sqlite", error_level=ErrorLevel.RAISE) if t is not None]
        if len(trees) != 1 or not isinstance(trees[0], (exp.Select, exp.SetOperation)):
            raise QueryError("validation", "Only one SELECT or WITH … SELECT is permitted.")
        tree = trees[0]
        for node in tree.walk():
            if node.key in FORBIDDEN_NODES or isinstance(node, (exp.Placeholder, exp.Parameter, exp.TableFromRows, exp.Values)):
                raise QueryError("validation", "An unsupported construct appeared in the SQL.")
            if isinstance(node, exp.With) and node.args.get("recursive"):
                raise QueryError("validation", "Recursive queries are not permitted.")
            if isinstance(node, exp.Table) and (node.db or node.catalog or not isinstance(node.this, exp.Identifier)):
                raise QueryError("validation", "Only named relations in the football database are permitted.")
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if isinstance(source, exp.Table) and source.name.lower() not in catalog:
                    raise QueryError("validation", f"Unknown football relation: {source.name[:130]}")
        try:
            qualify(tree.copy(), dialect="sqlite", schema=catalog, infer_schema=False, validate_qualify_columns=True)
        except SqlglotError as exc:
            raise QueryError("validation", "Schema resolution: " + str(exc)[:250]) from exc
    except (SqlglotError, RecursionError) as exc:
        raise QueryError("validation", "SQLite parse: " + str(exc).splitlines()[0][:220]) from exc


def run(sql: str, trace: dict, path: Path = DB):
    trace["validation"] = "failed"
    try:
        catalog = schema(path)
    except (sqlite3.Error, OSError) as exc:
        raise QueryError("validation", "The league database could not be opened read-only.") from exc
    validate(sql, catalog)
    trace["validation"] = "passed"
    seen = defaultdict(set)
    deadline = monotonic() + QUERY_SECONDS
    stage = "dry_run"

    def authorize(action, item, column, database, source):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and item in catalog:
            # SQLite sometimes omits the database for whole-table reads (e.g. COUNT(*)).
            # Only main has app tables: external schemas and ATTACH are forbidden.
            if database != "main" and not (database is None and column == ""):
                return sqlite3.SQLITE_DENY
            if column:
                seen[item].add(column)
            else:
                seen.setdefault(item, set())
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (column or "").lower() in ALLOWED_FUNCTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    try:
        with _connection(path) as con:
            con.set_authorizer(authorize)
            con.set_progress_handler(lambda: int(monotonic() >= deadline), 400)
            trace["database_touched"] = True
            trace["dry_run"] = "failed"
            # SQLite compiles the original SQL, confirming the actual table and column names.
            plan = con.execute("EXPLAIN QUERY PLAN " + sql).fetchmany(50)
            if not seen:
                raise QueryError("dry_run", "The query must read a relation from the football database.")
            trace.update(dry_run="passed", plan=[p[3] for p in plan])
            stage = "execution"
            trace["execution"] = "failed"
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description]
            limited = []
            size = 0
            # Keep both a row cap and a bounded JSON response size.
            while len(limited) <= MAX_ROWS:
                row = cur.fetchone()
                if row is None:
                    break
                if any(isinstance(v, bytes) or (isinstance(v, float) and not isfinite(v)) for v in row):
                    raise QueryError("execution", "The result contains a non-displayable SQLite value.")
                size += sum(len(v.encode("utf-8")) if isinstance(v, str) else 24 for v in row)
                if size > 180_000:
                    break
                limited.append(list(row))
                if monotonic() >= deadline:
                    raise QueryError("execution", "Query time limit exceeded.")
            else:
                row = True
            limited = limited[:MAX_ROWS]
            trace.update(execution="passed", row_count=len(limited), truncated=row is not None)
            return cols, limited
    except (sqlite3.Error, MemoryError, UnicodeError) as exc:
        detail = str(exc)
        if "interrupt" in detail or monotonic() >= deadline:
            detail = "Query time limit exceeded."
        raise QueryError(stage, detail[:280] or "SQLite resource limit exceeded.") from exc
    finally:
        trace["tables"] = sorted(seen)
        trace["columns"] = [f"{table}.{col}" for table in sorted(seen) for col in sorted(seen[table])]
        trace["elapsed_ms"] = round((monotonic() - (deadline - QUERY_SECONDS)) * 1000)

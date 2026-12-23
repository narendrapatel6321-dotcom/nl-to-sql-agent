"""The only way the agent opens the database."""
from __future__ import annotations

import threading
from pathlib import Path

import duckdb

from src.config import Settings, get_settings


def connect_readonly(
    path: Path | None = None, settings: Settings | None = None
) -> duckdb.DuckDBPyConnection:
    s = settings or get_settings()
    path = Path(path or s.db_file).resolve()
    # DuckDB still allows file access inside its temp directory, so it gets
    # its own folder that holds nothing else.
    tmp = path.parent / ".tmp"
    con = duckdb.connect(
        str(path),
        read_only=True,
        config={
            "enable_external_access": False,
            "autoload_known_extensions": False,
            "autoinstall_known_extensions": False,
            "allow_community_extensions": False,
            "memory_limit": s.db_memory_limit,
            "threads": s.db_threads,
            "temp_directory": str(tmp),
            "max_temp_directory_size": s.db_max_temp_size,
        },
    )
    con.execute("SET lock_configuration = true")  # must be last
    return con
    
def list_tables(con: duckdb.DuckDBPyConnection) -> frozenset[str]:
    rows = con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()
    return frozenset(r[0].lower() for r in rows)

def run_query(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    timeout_s: float | None = None,
    max_rows: int | None = None,
) -> tuple[list[str], list[tuple], bool]:
    """Return (columns, rows, truncated). DuckDB has no statement timeout,
    so a timer interrupts the connection. One query per connection at a time.

    The timeout is best-effort: con.interrupt() only takes effect when DuckDB
    reaches an internal checkpoint, so a query can overrun timeout_s. It is not
    a hard process kill."""
    s = get_settings()
    timeout_s = s.query_timeout_s if timeout_s is None else timeout_s
    max_rows = s.max_rows if max_rows is None else max_rows
    timed_out = threading.Event()

    def interrupt() -> None:
        timed_out.set()
        con.interrupt()

    timer = threading.Timer(timeout_s, interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchmany(max_rows + 1)
    except duckdb.InterruptException as e:
        if timed_out.is_set():
            raise TimeoutError(f"Query exceeded {timeout_s}s") from e
        raise
    finally:
        timer.cancel()
        timer.join()
    return columns, rows[:max_rows], len(rows) > max_rows

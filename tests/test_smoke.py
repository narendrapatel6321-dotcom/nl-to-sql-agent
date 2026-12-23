import duckdb
import pytest

from src.db import connect_readonly, run_query


@pytest.fixture
def sandbox(tmp_path):
    db = tmp_path / "t.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE t AS SELECT range AS x FROM range(10)")
    secret = tmp_path / "secret.csv"
    secret.write_text("LLM_API_KEY\nabc123\n")
    con = connect_readonly(db)
    yield con, secret, tmp_path
    con.close()


@pytest.mark.parametrize("sql", [
    "SELECT * FROM read_text('{secret}')",
    "SELECT * FROM read_csv('{secret}')",
    "SELECT * FROM read_blob('{secret}')",
    "SELECT * FROM '{secret}'",
    "WITH a AS (SELECT * FROM read_text('{secret}')) SELECT * FROM a",
    "SELECT * FROM glob('{dir}/*')",
    "COPY t TO '{dir}/out.csv'",
    "ATTACH '{dir}/other.duckdb' AS other",
    "INSTALL httpfs",
    "INSERT INTO t VALUES (1)",
    "DROP TABLE t",
    "SET enable_external_access = true",
    "SET memory_limit = '64GB'",
])
def test_blocked(sandbox, sql):
    con, secret, tmp = sandbox
    with pytest.raises(duckdb.Error):
        con.execute(sql.format(secret=secret.as_posix(), dir=tmp.as_posix())).fetchall()


def test_select_and_row_cap(sandbox):
    con, *_ = sandbox
    cols, rows, truncated = run_query(con, "SELECT x FROM t ORDER BY x;", max_rows=3)
    assert (cols, rows, truncated) == (["x"], [(0,), (1,), (2,)], True)


def test_timeout_then_connection_still_usable(sandbox):
    con, *_ = sandbox
    with pytest.raises(TimeoutError):
        run_query(con, "SELECT sum(hash(range)) FROM range(100000000000)", timeout_s=0.5)
    assert run_query(con, "SELECT count(*) FROM t")[1] == [(10,)]

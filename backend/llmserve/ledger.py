"""Load the gateway's ledger into DuckDB and run the queries in sql/usage.sql."""
import pathlib
import re

import duckdb

ROOT = pathlib.Path(__file__).resolve().parents[2]


def queries() -> dict:
    """The named queries in sql/usage.sql: each starts with a line `-- name: something`."""
    text = (ROOT / "sql" / "usage.sql").read_text()
    parts = re.split(r"^-- name: (\w+)\s*$", text, flags=re.M)
    return {name: body.strip() for name, body in zip(parts[1::2], parts[2::2])}


def connect(ledger_path, price_prompt: float = 0.50, price_completion: float = 1.50) -> duckdb.DuckDBPyConnection:
    """Prices are per million tokens, in whatever currency the reader likes; they are made up."""
    con = duckdb.connect()
    con.execute((ROOT / "sql" / "schema.sql").read_text())
    con.execute("INSERT INTO requests SELECT ts, id, key, status, outcome, prompt_tokens, completion_tokens, cached, stream, backend, attempts, ttft_ms, total_ms FROM read_json(?, format='newline_delimited', columns={ts:'BIGINT', id:'VARCHAR', key:'VARCHAR', status:'INTEGER', outcome:'VARCHAR', prompt_tokens:'BIGINT', completion_tokens:'BIGINT', cached:'BOOLEAN', stream:'BOOLEAN', backend:'VARCHAR', attempts:'INTEGER', ttft_ms:'DOUBLE', total_ms:'DOUBLE'})", [str(ledger_path)])
    con.execute("INSERT INTO prices VALUES (?, ?)", [price_prompt, price_completion])
    return con


def run(con, name: str) -> list:
    cur = con.execute(queries()[name])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]

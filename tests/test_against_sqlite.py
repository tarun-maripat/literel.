"""Differential testing: run the same random queries on LiteRel and SQLite."""

import random
import sqlite3

import pytest

from literel import Database

COLUMNS = ["id", "a", "b", "c"]


def build(seed):
    rng = random.Random(seed)
    ours, ref = Database(), sqlite3.connect(":memory:")
    schema = "CREATE TABLE t (id INTEGER PRIMARY KEY, a INT, b REAL, c TEXT)"
    ours.execute(schema)
    ref.execute(schema)
    rows = []
    for i in rng.sample(range(1, 2000), 300):
        rows.append((
            i,
            rng.choice([None, rng.randint(-50, 50)]),
            rng.choice([None, round(rng.uniform(-10, 10), 2)]),
            rng.choice([None, rng.choice(["apple", "banana", "cherry", "date", "fig"])]),
        ))
    ours.execute("BEGIN")
    for row in rows:
        ours.execute("INSERT INTO t VALUES (?, ?, ?, ?)", row)
        ref.execute("INSERT INTO t VALUES (?, ?, ?, ?)", row)
    ours.execute("COMMIT")
    return rng, ours, ref


def random_predicate(rng, depth=0):
    if depth < 2 and rng.random() < 0.4:
        op = rng.choice(["AND", "OR"])
        return f"({random_predicate(rng, depth + 1)} {op} {random_predicate(rng, depth + 1)})"
    choice = rng.random()
    if choice < 0.35:
        return f"id {rng.choice(['=', '<', '<=', '>', '>=', '!='])} {rng.randint(0, 2000)}"
    if choice < 0.55:
        return f"a {rng.choice(['=', '<', '>', '>='])} {rng.randint(-50, 50)}"
    if choice < 0.65:
        return f"b < {rng.uniform(-10, 10):.2f}"
    if choice < 0.75:
        return f"c {rng.choice(['LIKE', 'NOT LIKE'])} '{rng.choice(['%an%', 'a%', '_ig', '%e'])}'"
    if choice < 0.85:
        return f"{rng.choice(COLUMNS[1:])} IS {rng.choice(['', 'NOT '])}NULL"
    if choice < 0.93:
        lo = rng.randint(0, 1500)
        return f"id BETWEEN {lo} AND {lo + rng.randint(0, 400)}"
    return f"c IN ('apple', 'fig', NULL)"


@pytest.mark.parametrize("seed", range(6))
def test_random_filters_match_sqlite(seed):
    rng, ours, ref = build(seed)
    for _ in range(80):
        where = random_predicate(rng)
        sql = f"SELECT id, a, b, c FROM t WHERE {where} ORDER BY id"
        assert ours.query(sql) == ref.execute(sql).fetchall(), sql


@pytest.mark.parametrize("seed", range(3))
def test_random_aggregates_match_sqlite(seed):
    rng, ours, ref = build(100 + seed)
    for _ in range(30):
        where = random_predicate(rng)
        sql = (f"SELECT c, COUNT(*), COUNT(a), SUM(a), MIN(b), MAX(b) FROM t "
               f"WHERE {where} GROUP BY c ORDER BY c")
        assert ours.query(sql) == ref.execute(sql).fetchall(), sql


@pytest.mark.parametrize("seed", range(3))
def test_random_updates_and_deletes_match_sqlite(seed):
    rng, ours, ref = build(200 + seed)
    for _ in range(40):
        where = random_predicate(rng)
        if rng.random() < 0.5:
            sql = f"UPDATE t SET a = a + {rng.randint(1, 5)}, c = 'upd' WHERE {where}"
        else:
            sql = f"DELETE FROM t WHERE {where}"
        ours.execute(sql)
        ref.execute(sql)
    check = "SELECT * FROM t ORDER BY id"
    assert ours.query(check) == ref.execute(check).fetchall()

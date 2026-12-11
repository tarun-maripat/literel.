import os

import pytest

from literel import Database, ExecutionError
from literel.errors import SimulatedCrash
from literel.pager import PAGE_SIZE


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "test.db")


def test_data_persists_across_reopen(path):
    with Database(path) as db:
        db.execute("CREATE TABLE t (id INT PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO t VALUES (1, 'one'), (2, 'two')")
    with Database(path) as db:
        assert db.query("SELECT * FROM t") == [(1, "one"), (2, "two")]
        assert db.tables() == ["t"]


def test_rollback_discards_changes(path):
    with Database(path) as db:
        db.execute("CREATE TABLE t (id INT PRIMARY KEY)")
        db.execute("BEGIN; INSERT INTO t VALUES (1); CREATE TABLE u (x INT)")
        assert db.query("SELECT COUNT(*) FROM t") == [(1,)]
        db.execute("ROLLBACK")
        assert db.query("SELECT COUNT(*) FROM t") == [(0,)]
        assert db.tables() == ["t"]


def test_uncommitted_transaction_is_lost_on_close(path):
    with Database(path) as db:
        db.execute("CREATE TABLE t (id INT PRIMARY KEY)")
        db.execute("BEGIN")
        db.execute("INSERT INTO t VALUES (1)")
    with Database(path) as db:
        assert db.query("SELECT * FROM t") == []


def test_failed_statement_keeps_transaction_open(path):
    with Database(path) as db:
        db.execute("CREATE TABLE t (id INT PRIMARY KEY)")
        db.execute("BEGIN")
        db.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(Exception):
            db.execute("INSERT INTO t VALUES (2), (1)")
        db.execute("INSERT INTO t VALUES (3)")
        db.execute("COMMIT")
        assert db.query("SELECT id FROM t") == [(1,), (3,)]


def test_transaction_misuse():
    db = Database()
    with pytest.raises(ExecutionError):
        db.execute("COMMIT")
    db.execute("BEGIN")
    with pytest.raises(ExecutionError):
        db.execute("BEGIN")


def _seed(path, n=2000):
    db = Database(path)
    db.execute("CREATE TABLE t (id INT PRIMARY KEY, v TEXT)")
    db.execute("BEGIN")
    for start in range(0, n, 200):
        db.execute("INSERT INTO t VALUES " + ", ".join(f"({i}, 'orig-{i}')" for i in range(start, start + 200)))
    db.execute("COMMIT")
    return db


@pytest.mark.parametrize("crash_after", [0, 1, 3, 10])
def test_crash_during_commit_is_rolled_back_on_reopen(path, crash_after):
    db = _seed(path)
    size_before = os.path.getsize(path)
    db.execute("BEGIN")
    db.execute("UPDATE t SET v = 'changed'")
    db.execute("INSERT INTO t VALUES " + ", ".join(f"({i}, 'new')" for i in range(5000, 5300)))
    db.pager._fail_after_writes = crash_after
    with pytest.raises(SimulatedCrash):
        db.execute("COMMIT")
    db.pager.file.close()  # the process "dies": no cleanup runs
    assert os.path.exists(path + "-journal")

    with Database(path) as recovered:
        assert not os.path.exists(path + "-journal")
        assert os.path.getsize(path) == size_before
        rows = recovered.query("SELECT COUNT(*), MIN(v), MAX(v) FROM t")
        assert rows == [(2000, "orig-0", "orig-999")]


def test_torn_journal_is_ignored(path):
    db = _seed(path, n=400)
    db.close()
    with open(path + "-journal", "wb") as journal:
        journal.write(b"LRJ1" + b"\x00" * 100)  # incomplete: bad checksum
    with Database(path) as reopened:
        assert reopened.query("SELECT COUNT(*) FROM t") == [(400,)]
    assert not os.path.exists(path + "-journal")


def test_not_a_database(path):
    with open(path, "wb") as f:
        f.write(b"hello" * PAGE_SIZE)
    with pytest.raises(Exception, match="not a LiteRel database"):
        Database(path)


def test_dropped_table_pages_are_reused(path):
    with Database(path) as db:
        db.execute("CREATE TABLE a (id INT PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO a VALUES " + ", ".join(f"({i}, '{'x' * 200}')" for i in range(500)))
        size = os.path.getsize(path)
        db.execute("DROP TABLE a")
        db.execute("CREATE TABLE b (id INT PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO b VALUES " + ", ".join(f"({i}, '{'x' * 200}')" for i in range(500)))
        assert os.path.getsize(path) <= size + PAGE_SIZE

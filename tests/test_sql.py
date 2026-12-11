import pytest

from literel import (CatalogError, ConstraintError, Database, ExecutionError,
                     SQLSyntaxError)


@pytest.fixture
def db():
    d = Database()
    d.execute("""
        CREATE TABLE emp (id INT PRIMARY KEY, name TEXT NOT NULL, dept TEXT, salary REAL);
        INSERT INTO emp VALUES
            (1, 'Asha', 'eng', 120.0), (2, 'Ravi', 'eng', 95.5),
            (3, 'Meera', 'sales', 70.0), (4, 'John', 'sales', NULL),
            (5, 'Kiran', 'hr', 60.0), (6, 'Zoya', NULL, 88.0);
    """)
    return d


def test_select_where_order_limit(db):
    rows = db.query("SELECT name FROM emp WHERE salary > 65 ORDER BY salary DESC LIMIT 3")
    assert rows == [("Asha",), ("Ravi",), ("Zoya",)]


def test_offset_and_positional_order(db):
    assert db.query("SELECT id, name FROM emp ORDER BY 2 LIMIT 2 OFFSET 1") == [(4, "John"), (5, "Kiran")]


def test_null_semantics(db):
    assert db.query("SELECT id FROM emp WHERE dept IS NULL") == [(6,)]
    assert db.query("SELECT id FROM emp WHERE salary IS NOT NULL AND salary < 80") == [(3,), (5,)]
    # NULL comparisons are unknown, so neither side matches row 4
    assert len(db.query("SELECT id FROM emp WHERE salary > 0 OR salary <= 0")) == 5
    assert db.query("SELECT NULL = NULL, 1 + NULL, coalesce(NULL, 'x')") == [(None, None, "x")]


def test_aggregates_group_by_having(db):
    rows = db.query("""
        SELECT dept, COUNT(*) AS n, COUNT(salary), AVG(salary) AS avg_sal, MAX(name)
        FROM emp WHERE dept IS NOT NULL
        GROUP BY dept HAVING COUNT(*) >= 2 ORDER BY dept
    """)
    assert rows == [("eng", 2, 2, 107.75, "Ravi"), ("sales", 2, 1, 70.0, "Meera")]


def test_aggregate_on_empty_table():
    d = Database()
    d.execute("CREATE TABLE t (a INT)")
    assert d.query("SELECT COUNT(*), SUM(a), MIN(a) FROM t") == [(0, None, None)]
    assert d.query("SELECT a, COUNT(*) FROM t GROUP BY a") == []


def test_order_by_aggregate_and_alias(db):
    rows = db.query("SELECT dept, SUM(salary) AS total FROM emp GROUP BY dept ORDER BY total DESC")
    assert rows[0] == ("eng", 215.5)
    assert rows[-1] == (None, 88.0) or rows[-1][1] == 60.0


def test_like_in_between_distinct(db):
    assert db.query("SELECT name FROM emp WHERE name LIKE '%r%' ORDER BY id") == [("Ravi",), ("Meera",), ("Kiran",)]
    assert db.query("SELECT id FROM emp WHERE dept IN ('hr', 'sales') ORDER BY id") == [(3,), (4,), (5,)]
    assert db.query("SELECT id FROM emp WHERE id NOT BETWEEN 2 AND 5") == [(1,), (6,)]
    assert db.query("SELECT DISTINCT dept FROM emp WHERE dept IS NOT NULL ORDER BY dept") == [("eng",), ("hr",), ("sales",)]


def test_expressions_without_from(db):
    assert db.query("SELECT 7 / 2, -7 / 2, 7 % 3, 7.0 / 2, 'a' || 'b', 1 / 0") == [(3, -3, 1, 3.5, "ab", None)]
    assert db.query("SELECT length('hello'), upper('x'), abs(-3), round(2.567, 2)") == [(5, "X", 3, 2.57)]


def test_parameters(db):
    assert db.query("SELECT name FROM emp WHERE id = ?", (3,)) == [("Meera",)]
    db.execute("INSERT INTO emp VALUES (?, ?, ?, ?)", (10, "O'Neil", "eng", 1.0))
    assert db.query("SELECT name FROM emp WHERE id = 10") == [("O'Neil",)]
    with pytest.raises(ExecutionError):
        db.execute("SELECT ? + ?", (1,))


def test_update_and_delete(db):
    assert db.execute("UPDATE emp SET salary = salary * 2 WHERE dept = 'eng'").rowcount == 2
    assert db.query("SELECT salary FROM emp WHERE id = 1") == [(240.0,)]
    assert db.execute("DELETE FROM emp WHERE salary IS NULL").rowcount == 1
    assert db.query("SELECT COUNT(*) FROM emp") == [(5,)]


def test_update_primary_key_shift(db):
    db.execute("UPDATE emp SET id = id + 1")
    assert db.query("SELECT id FROM emp ORDER BY id") == [(i,) for i in range(2, 8)]
    with pytest.raises(ConstraintError):
        db.execute("UPDATE emp SET id = 2 WHERE id > 5")
    assert db.query("SELECT COUNT(*) FROM emp") == [(6,)]  # statement was undone


def test_auto_increment_and_hidden_rowid():
    d = Database()
    d.execute("CREATE TABLE a (id INTEGER PRIMARY KEY, v TEXT)")
    d.execute("INSERT INTO a (v) VALUES ('x'), ('y')")
    d.execute("INSERT INTO a VALUES (10, 'z')")
    d.execute("INSERT INTO a (v) VALUES ('w')")
    assert d.query("SELECT id FROM a") == [(1,), (2,), (10,), (11,)]
    d.execute("CREATE TABLE log (msg TEXT)")
    d.execute("INSERT INTO log VALUES ('one'), ('two'), ('one')")
    assert d.query("SELECT msg, COUNT(*) FROM log GROUP BY msg ORDER BY msg") == [("one", 2), ("two", 1)]


def test_constraints(db):
    with pytest.raises(ConstraintError):
        db.execute("INSERT INTO emp VALUES (1, 'dup', 'x', 1.0)")
    with pytest.raises(ConstraintError):
        db.execute("INSERT INTO emp (id, dept) VALUES (50, 'x')")  # name is NOT NULL
    with pytest.raises(ConstraintError):
        db.execute("INSERT INTO emp VALUES (51, 42, 'x', 1.0)")  # TEXT expected
    with pytest.raises(ConstraintError):
        db.execute("INSERT INTO emp VALUES (52, 'a', 'b', 'not a number')")


def test_multi_row_insert_is_atomic(db):
    with pytest.raises(ConstraintError):
        db.execute("INSERT INTO emp VALUES (100, 'ok', 'x', 1.0), (1, 'dup', 'x', 1.0)")
    assert db.query("SELECT COUNT(*) FROM emp WHERE id = 100") == [(0,)]


def test_ddl_errors():
    d = Database()
    with pytest.raises(CatalogError):
        d.execute("SELECT * FROM missing")
    d.execute("CREATE TABLE t (a INT)")
    with pytest.raises(CatalogError):
        d.execute("CREATE TABLE t (b INT)")
    d.execute("CREATE TABLE IF NOT EXISTS t (b INT)")
    with pytest.raises(CatalogError):
        d.execute("CREATE TABLE u (name TEXT PRIMARY KEY)")
    with pytest.raises(CatalogError):
        d.execute("SELECT nope FROM t")
    d.execute("DROP TABLE t")
    d.execute("DROP TABLE IF EXISTS t")
    assert d.tables() == []


@pytest.mark.parametrize("sql", [
    "SELEC 1", "SELECT FROM t", "INSERT INTO t VALUES (1", "SELECT 'unterminated",
    "CREATE TABLE t ()", "SELECT 1 SELECT 2", "SELECT SUM(*)",
])
def test_syntax_errors(sql):
    with pytest.raises(SQLSyntaxError):
        Database().execute(sql)


def test_aggregate_in_where_is_rejected(db):
    with pytest.raises(ExecutionError):
        db.execute("SELECT * FROM emp WHERE COUNT(*) > 1")


def test_explain_shows_index_usage(db):
    plan = [r[0] for r in db.query("EXPLAIN SELECT name FROM emp WHERE id = 3")]
    assert plan[-1].strip() == "IndexLookup emp (id = 3)"
    plan = [r[0] for r in db.query("EXPLAIN SELECT * FROM emp WHERE id > 2 AND id <= 5 AND name LIKE 'a%'")]
    assert plan[-1].strip() == "IndexRangeScan emp (id > 2 AND id <= 5)"
    plan = [r[0] for r in db.query("EXPLAIN SELECT * FROM emp WHERE salary > 2")]
    assert plan[-1].strip() == "FullScan emp"
    plan = [r[0] for r in db.query("EXPLAIN SELECT * FROM emp ORDER BY id")]
    assert "skipped" in plan[0]
    plan = [r[0] for r in db.query("EXPLAIN DELETE FROM emp WHERE 4 >= id")]
    assert plan[-1].strip() == "IndexRangeScan emp (id <= 4)"


def test_index_lookup_reads_few_pages():
    d = Database()
    d.execute("CREATE TABLE big (id INT PRIMARY KEY, payload TEXT)")
    d.execute("BEGIN")
    for start in range(0, 20000, 500):
        values = ", ".join(f"({i}, 'row number {i}')" for i in range(start, start + 500))
        d.execute(f"INSERT INTO big VALUES {values}")
    d.execute("COMMIT")
    point = d.execute("SELECT * FROM big WHERE id = 12345")
    scan = d.execute("SELECT * FROM big WHERE payload = 'row number 12345'")
    assert point.rows == scan.rows == [(12345, "row number 12345")]
    assert point.pages_read <= 4
    assert scan.pages_read > 50 * point.pages_read

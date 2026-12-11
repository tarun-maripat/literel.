# LiteRel

**A relational database engine built from scratch in Python: B+ tree storage, a SQL parser, a query planner and crash-safe transactions, with no dependencies.**

![tests](https://github.com/tarun-maripat/literel/actions/workflows/ci.yml/badge.svg)

LiteRel stores tables in a single file of 4 KiB pages, indexes every table by
its primary key in a disk-backed B+ tree, parses a useful subset of SQL, picks
an index or a full scan for each query, and survives a crash in the middle of
a commit without corrupting data. It is small enough to read in an afternoon
(about 2,200 lines) and is tested against SQLite as a reference.

```
literel> CREATE TABLE emp (id INT PRIMARY KEY, name TEXT NOT NULL, dept TEXT, salary REAL);
literel> INSERT INTO emp (name, dept, salary) VALUES ('Asha','eng',120), ('Ravi','eng',95.5), ('Meera','sales',70);
literel> SELECT dept, COUNT(*) AS n, AVG(salary) FROM emp GROUP BY dept ORDER BY n DESC;
+-------+---+-------------+
| dept  | n | AVG(salary) |
+-------+---+-------------+
| eng   | 2 | 107.75      |
| sales | 1 | 70          |
+-------+---+-------------+
(2 rows)
literel> EXPLAIN SELECT name FROM emp WHERE id BETWEEN 2 AND 9 AND salary > 50 ORDER BY id;
Sort [id] (satisfied by primary-key order, skipped)
  Project [name]
    Filter (id >= 2 AND id <= 9 AND salary > 50)
      IndexRangeScan emp (id >= 2 AND id <= 9)
```

## Features

| Area | What is implemented |
|---|---|
| **Storage** | Fixed 4 KiB pages, LRU page cache, free list so pages from dropped tables are reused |
| **Indexing** | B+ tree with linked leaves; byte-balanced leaf splits for variable-length rows; stable root page |
| **SQL** | `CREATE/DROP TABLE`, `INSERT` (multi-row), `SELECT`, `UPDATE`, `DELETE`, `WHERE`, `ORDER BY`, `LIMIT/OFFSET`, `DISTINCT`, `GROUP BY`, `HAVING`, `BETWEEN`, `IN`, `LIKE`, `IS NULL`, `?` parameters |
| **Functions** | `COUNT SUM AVG MIN MAX`, `LOWER UPPER LENGTH ABS ROUND COALESCE` |
| **Types & constraints** | `INT`, `REAL`, `TEXT`, `NULL`; `PRIMARY KEY` (auto-increment), `NOT NULL`, type checking |
| **Planner** | Turns predicates on the primary key into point lookups or range scans; skips sorting when key order already matches; `EXPLAIN` |
| **Transactions** | `BEGIN/COMMIT/ROLLBACK`, autocommit, statement-level atomicity, rollback journal with CRC32 for crash recovery |
| **Semantics** | Three-valued logic for `NULL`, SQLite-compatible ordering (NULL < numbers < text) and integer division |

## Quick start

```bash
git clone https://github.com/tarun-maripat/literel.git
cd literel
python -m literel shop.db          # interactive shell (Python 3.10+, no dependencies)
```

Use it as a library:

```python
from literel import connect

with connect("shop.db") as db:
    db.execute("CREATE TABLE IF NOT EXISTS items (id INT PRIMARY KEY, name TEXT, price REAL)")
    db.execute("INSERT INTO items (name, price) VALUES (?, ?)", ("pen", 1.5))
    print(db.query("SELECT * FROM items WHERE price < ?", (5,)))
```

Shell meta commands: `.tables`, `.schema`, `.stats on` (pages read and time per query), `.help`, `.exit`.

## Architecture

```
SQL text ──► lexer.py ──► parser.py ──► AST (nodes.py)
                                           │
                    planner.py ◄───────────┤  choose IndexLookup / IndexRangeScan / FullScan
                                           ▼
                                      executor.py   filter, aggregate, sort, project
                                           │
               catalog.py (schemas) ──► btree.py    B+ tree per table, keyed by primary key
                                           │
                                       pager.py     page cache, free list, journal, commit
                                           │
                                        file.db  +  file.db-journal (only during a commit)
```

### Storage format

* **Page 0** is the header: magic bytes, format version, page count, free-list head.
* **Page 1** is the root of the *catalog*, itself a B+ tree that maps table id → JSON schema.
* Every table is a B+ tree keyed by its `INT PRIMARY KEY`. Tables without one get a hidden auto-incrementing row id.
* Rows are encoded as a null bitmap followed by the non-null values (8-byte ints and doubles, length-prefixed UTF-8 text).

```
leaf page:      [type=1][n:u16][next_leaf:u32]  n × [key:i64][len:u16][row bytes]
internal page:  [type=2][n:u16][child0:u32]     n × [key:i64][child:u32]
```

**Why rows are capped at 1,200 bytes.** A leaf that overflows holds at most
`4089 + M` bytes of cells, where `M` is the largest cell. Splitting at the
first cell where the running total reaches half gives halves of at most
`(4089 + M)/2 + M` bytes, which fits in a page as long as `M ≤ 1363`. A cell
is a 10-byte header plus the row, so 1,200 bytes leaves some margin.

### Crash safety

A commit (1) writes the *original* contents of every page it will overwrite,
plus a CRC32, to `file.db-journal` and fsyncs it; (2) writes the new pages
into the database and fsyncs; (3) deletes the journal. Deleting the journal
is the commit point. On open, a journal whose checksum is valid means a
commit was interrupted, so the original pages are restored and the file is
truncated back. A journal with a bad checksum was never finished, so the
database file was never touched and the journal is discarded.

The tests use a fault-injection hook to "crash" after 0, 1, 3 or 10 page
writes and check that reopening the file restores the last committed state.

## Performance

`python benchmarks/bench.py` on a 50,000-row table (file-backed, 4.8 MiB):

| Query | Access path | Pages read | Time |
|---|---|---:|---:|
| `WHERE id = ?` | IndexLookup | **3** | 0.08 ms |
| `WHERE email = ?` | FullScan | 1,215 | 86 ms |
| `WHERE id BETWEEN 1000 AND 1999` | IndexRangeScan | 26 | – |

The B+ tree is 3 levels deep at this size, so a point lookup reads exactly one
page per level: about **1,000× faster** than scanning. Bulk insert runs at
about 13k rows/s inside one transaction.

## Testing

```bash
pip install pytest
python -m pytest -q
```

56 tests cover:

* **B+ tree:** 20,000 random insert/delete/search operations checked against a Python `dict`, variable-size rows up to the limit, range bounds, and page reuse after `DROP`.
* **SQL:** filters, `NULL` logic, aggregates, `GROUP BY/HAVING`, constraints, parameters, syntax errors, and `EXPLAIN` output.
* **Differential tests:** hundreds of randomly generated `WHERE` clauses, aggregates, `UPDATE`s and `DELETE`s run on both LiteRel and SQLite, with results compared row by row.
* **Durability:** reopening files, rollback, simulated crashes during commit, torn journals.

## Design decisions and limits

* **No node merging on delete.** Under-full leaves are kept and scans skip them. This keeps deletion simple; space is reclaimed when the table is dropped.
* **One index per table** (the primary key). Secondary indexes would reuse the same B+ tree with `(value, pk)` keys.
* **Single writer, no concurrency control**: one connection per file.
* **No joins or subqueries yet.**

Possible next steps: secondary indexes, nested-loop and hash joins, a write-ahead log in place of the rollback journal, and `ALTER TABLE`.

## Project layout

```
literel/
  pager.py      page I/O, LRU cache, free list, rollback journal, recovery
  btree.py      B+ tree: search, range scan, insert with splits, delete
  record.py     row serialization and type coercion
  catalog.py    table schemas stored in their own B+ tree
  lexer.py      tokenizer
  parser.py     recursive-descent parser
  nodes.py      AST definitions and SQL renderer
  planner.py    access-path selection
  executor.py   expression evaluation and statement execution
  database.py   public API and transaction handling
  cli.py        interactive shell
tests/          pytest suite (including differential tests against SQLite)
benchmarks/     lookup-vs-scan benchmark
```

## License

MIT

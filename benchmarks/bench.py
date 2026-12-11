"""Compare primary-key lookups with full scans on a file-backed table.

Run:  python benchmarks/bench.py [rows]
"""

import os
import random
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from literel import Database  # noqa: E402


def main(n=50000):
    path = os.path.join(tempfile.mkdtemp(), "bench.db")
    db = Database(path)
    db.execute("CREATE TABLE users (id INT PRIMARY KEY, email TEXT, age INT)")

    started = time.perf_counter()
    db.execute("BEGIN")
    for start in range(0, n, 1000):
        values = ", ".join(f"({i}, 'user{i}@example.com', {18 + i % 60})" for i in range(start, start + 1000))
        db.execute(f"INSERT INTO users VALUES {values}")
    db.execute("COMMIT")
    insert_s = time.perf_counter() - started

    rng = random.Random(0)
    probes = [rng.randrange(n) for _ in range(200)]

    def measure(sql_for):
        pages, t0 = 0, time.perf_counter()
        for key in probes:
            pages += db.execute(sql_for(key)).pages_read
        return (time.perf_counter() - t0) / len(probes) * 1000, pages / len(probes)

    pk_ms, pk_pages = measure(lambda k: f"SELECT * FROM users WHERE id = {k}")
    scan_ms, scan_pages = measure(lambda k: f"SELECT * FROM users WHERE email = 'user{k}@example.com'")
    range_res = db.execute(f"SELECT COUNT(*) FROM users WHERE id BETWEEN 1000 AND 1999")

    from literel.btree import BTree
    tree_depth = BTree(db.pager, db.catalog.get("users").root).depth()

    print(f"rows                     : {n:,}")
    print(f"file size                : {os.path.getsize(path) / 1024:,.0f} KiB")
    print(f"B+ tree depth            : {tree_depth}")
    print(f"bulk insert              : {insert_s:.2f} s ({n / insert_s:,.0f} rows/s)")
    print(f"PK lookup  (IndexLookup) : {pk_ms:7.3f} ms/query, {pk_pages:7.1f} pages/query")
    print(f"non-key    (FullScan)    : {scan_ms:7.3f} ms/query, {scan_pages:7.1f} pages/query")
    print(f"1,000-row range scan     : {range_res.pages_read} pages")
    print(f"speed-up from the index  : {scan_ms / pk_ms:,.0f}x")
    db.close()


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 50000)

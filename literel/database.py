"""Public entry point: the :class:`Database` connection object."""

from . import nodes as N
from .btree import BTree
from .catalog import CATALOG_ROOT, Catalog
from .errors import ExecutionError
from .executor import Executor, Result
from .pager import Pager
from .parser import parse


class Database:
    """A connection to a LiteRel database file (or ``":memory:"``).

    Every statement runs in its own transaction unless an explicit
    ``BEGIN`` is open. A failing statement is undone on its own (statement-
    level atomicity) without aborting the surrounding transaction.
    """

    def __init__(self, path=":memory:", cache_size=256):
        self.pager = Pager(path, cache_size=cache_size)
        if self.pager.is_new:
            root = BTree.create(self.pager).root
            assert root == CATALOG_ROOT
            self.pager.commit()
        self.catalog = Catalog(self.pager)
        self.executor = Executor(self.pager, self.catalog)
        self.in_transaction = False

    # ------------------------------------------------------------------ API
    def execute(self, sql, params=()):
        """Run one or more statements and return the last statement's Result."""
        statements, n_params = parse(sql)
        params = tuple(params)
        if n_params != len(params):
            raise ExecutionError(f"statement uses {n_params} parameter(s), {len(params)} given")
        result = Result()
        for stmt in statements:
            result = self._run(stmt, params)
        return result

    def query(self, sql, params=()):
        """Shortcut returning just the rows of a SELECT."""
        return self.execute(sql, params).rows

    def tables(self):
        return sorted(self.catalog.tables)

    def schema(self, name):
        return self.catalog.get(name).to_sql()

    def close(self):
        if self.in_transaction:
            self.pager.rollback()
            self.in_transaction = False
        self.pager.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------- internals
    def _run(self, stmt, params):
        if isinstance(stmt, N.Begin):
            if self.in_transaction:
                raise ExecutionError("a transaction is already open")
            self.in_transaction = True
            return Result(message="transaction started")
        if isinstance(stmt, N.Commit):
            if not self.in_transaction:
                raise ExecutionError("no transaction is open")
            self.pager.commit()
            self.in_transaction = False
            return Result(message="committed")
        if isinstance(stmt, N.Rollback):
            if not self.in_transaction:
                raise ExecutionError("no transaction is open")
            self.pager.rollback()
            self.catalog.reload()
            self.in_transaction = False
            return Result(message="rolled back")

        savepoint = self.pager.savepoint()
        before = self.pager.stats["page_reads"]
        try:
            result = self.executor.run(stmt, params)
            if not self.in_transaction:
                self.pager.commit()
        except Exception:
            self.pager.restore(savepoint)
            self.catalog.reload()
            raise
        result.pages_read = self.pager.stats["page_reads"] - before
        return result


def connect(path=":memory:", **kwargs):
    return Database(path, **kwargs)

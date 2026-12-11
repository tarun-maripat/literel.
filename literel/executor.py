"""Expression evaluation and statement execution."""

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, List, Optional

from . import nodes as N
from .btree import BTree
from .errors import CatalogError, ConstraintError, ExecutionError
from .planner import plan_access
from .record import coerce, decode_row, encode_row


@dataclass
class Result:
    columns: List[str] = field(default_factory=list)
    rows: List[tuple] = field(default_factory=list)
    rowcount: int = 0
    message: str = ""
    pages_read: int = 0


# ---------------------------------------------------------------- evaluation
@dataclass
class Context:
    row: tuple
    colmap: dict
    params: tuple
    group: Optional[list] = None   # rows of the current group (aggregates)
    aliases: Optional[dict] = None  # output columns, visible to ORDER BY


def sort_key(value):
    """Total order over SQL values: NULL < numbers < text."""
    if value is None:
        return (0, 0)
    if isinstance(value, str):
        return (2, value)
    return (1, value)


def truthy(value):
    return value is not None and bool(value)


def _like_regex(pattern):
    out = []
    for ch in pattern:
        out.append(".*" if ch == "%" else "." if ch == "_" else re.escape(ch))
    return re.compile("".join(out), re.IGNORECASE | re.DOTALL)


def _check_number(value, op):
    if isinstance(value, str):
        raise ExecutionError(f"operator {op!r} needs numbers, got text {value!r}")


def _arith(op, a, b):
    _check_number(a, op)
    _check_number(b, op)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        return None  # division by zero yields NULL, as in SQLite
    if op == "/":
        if isinstance(a, int) and isinstance(b, int):
            q = abs(a) // abs(b)
            return q if (a >= 0) == (b >= 0) else -q
        return a / b
    if not (isinstance(a, int) and isinstance(b, int)):
        raise ExecutionError("operator '%' needs integers")
    r = abs(a) % abs(b)
    return r if a >= 0 else -r


_COMPARE = {
    "=": lambda x, y: x == y, "!=": lambda x, y: x != y,
    "<": lambda x, y: x < y, "<=": lambda x, y: x <= y,
    ">": lambda x, y: x > y, ">=": lambda x, y: x >= y,
}


def evaluate(expr, ctx):
    if isinstance(expr, N.Literal):
        return expr.value
    if isinstance(expr, N.Param):
        if expr.index >= len(ctx.params):
            raise ExecutionError("not enough parameters supplied")
        return ctx.params[expr.index]
    if isinstance(expr, N.Column):
        if ctx.aliases is not None and expr.table is None and expr.name in ctx.aliases:
            return ctx.aliases[expr.name]
        try:
            return ctx.row[ctx.colmap[expr.name]]
        except KeyError:
            raise CatalogError(f"no such column: {expr.name}") from None
    if isinstance(expr, N.Unary):
        value = evaluate(expr.operand, ctx)
        if expr.op == "NOT":
            return None if value is None else int(not value)
        if value is None:
            return None
        _check_number(value, "-")
        return -value
    if isinstance(expr, N.Binary):
        op = expr.op
        if op in ("AND", "OR"):
            left = evaluate(expr.left, ctx)
            if op == "AND" and left is not None and not left:
                return 0
            if op == "OR" and truthy(left):
                return 1
            right = evaluate(expr.right, ctx)
            if op == "AND":
                if right is not None and not right:
                    return 0
                return None if left is None or right is None else 1
            if truthy(right):
                return 1
            return None if left is None or right is None else 0
        left, right = evaluate(expr.left, ctx), evaluate(expr.right, ctx)
        if left is None or right is None:
            return None
        if op in _COMPARE:
            return int(_COMPARE[op](sort_key(left), sort_key(right)))
        if op == "||":
            return f"{left}{right}"
        return _arith(op, left, right)
    if isinstance(expr, N.IsNull):
        is_null = evaluate(expr.operand, ctx) is None
        return int(is_null != expr.negated)
    if isinstance(expr, N.Like):
        value, pattern = evaluate(expr.operand, ctx), evaluate(expr.pattern, ctx)
        if value is None or pattern is None:
            return None
        matched = _like_regex(str(pattern)).fullmatch(str(value)) is not None
        return int(matched != expr.negated)
    if isinstance(expr, N.InList):
        value = evaluate(expr.operand, ctx)
        if value is None:
            return None
        saw_null = False
        for item in expr.items:
            candidate = evaluate(item, ctx)
            if candidate is None:
                saw_null = True
            elif sort_key(candidate) == sort_key(value):
                return int(not expr.negated)
        return None if saw_null else int(expr.negated)
    if isinstance(expr, N.Func):
        return _call(expr, ctx)
    raise ExecutionError(f"cannot evaluate {expr!r}")


def _call(func, ctx):
    name = func.name
    if func.is_aggregate:
        if ctx.group is None:
            raise ExecutionError(f"aggregate {name.upper()}() is not allowed here")
        if func.star:
            return len(ctx.group)
        if len(func.args) != 1:
            raise ExecutionError(f"{name.upper()}() takes exactly one argument")
        inner = Context(None, ctx.colmap, ctx.params)
        values = []
        for row in ctx.group:
            inner.row = row
            value = evaluate(func.args[0], inner)
            if value is not None:
                values.append(value)
        if name == "count":
            return len(values)
        if not values:
            return None
        if name in ("sum", "avg"):
            for v in values:
                _check_number(v, name.upper())
            total = sum(values)
            return total if name == "sum" else total / len(values)
        pick = min if name == "min" else max
        return pick(values, key=sort_key)

    args = [evaluate(a, ctx) for a in func.args]
    scalar = {
        "lower": (1, lambda s: s.lower()), "upper": (1, lambda s: s.upper()),
        "length": (1, lambda s: len(str(s))), "abs": (1, abs),
        "round": (None, lambda x, d=0: round(x, int(d))),
        "coalesce": (None, None),
    }
    if name not in scalar:
        raise ExecutionError(f"unknown function {name}()")
    arity, impl = scalar[name]
    if name == "coalesce":
        return next((a for a in args if a is not None), None)
    if arity is not None and len(args) != arity:
        raise ExecutionError(f"{name.upper()}() takes {arity} argument(s)")
    if any(a is None for a in args):
        return None
    try:
        return impl(*args)
    except (TypeError, AttributeError):
        raise ExecutionError(f"bad argument type for {name.upper()}()") from None


def check_columns(expr, colmap, aliases=()):
    """Reject unknown column names before any row is read."""
    if expr is None:
        return
    if isinstance(expr, N.Column):
        if expr.name not in colmap and expr.name not in aliases:
            raise CatalogError(f"no such column: {expr.name}")
        return
    if isinstance(expr, N.Unary):
        check_columns(expr.operand, colmap, aliases)
    elif isinstance(expr, N.Binary):
        check_columns(expr.left, colmap, aliases)
        check_columns(expr.right, colmap, aliases)
    elif isinstance(expr, N.IsNull):
        check_columns(expr.operand, colmap, aliases)
    elif isinstance(expr, N.Like):
        check_columns(expr.operand, colmap, aliases)
        check_columns(expr.pattern, colmap, aliases)
    elif isinstance(expr, N.InList):
        for sub in [expr.operand, *expr.items]:
            check_columns(sub, colmap, aliases)
    elif isinstance(expr, N.Func):
        for arg in expr.args:
            check_columns(arg, colmap, aliases)


# ------------------------------------------------------------------ tables
class TableHandle:
    def __init__(self, pager, schema):
        self.schema = schema
        self.tree = BTree(pager, schema.root)
        self.types = schema.types

    def scan(self, path):
        if path.kind == "lookup":
            payload = self.tree.search(path.lo)
            if payload is not None:
                yield path.lo, decode_row(payload, self.types)
            return
        if path.kind == "range":
            items = self.tree.scan(path.lo, path.hi, path.lo_incl, path.hi_incl)
        else:
            items = self.tree.scan()
        for key, payload in items:
            yield key, decode_row(payload, self.types)

    def key_for(self, row):
        pk = self.schema.pk_index
        return row[pk] if pk is not None else None

    def next_key(self):
        top = self.tree.max_key()
        return 1 if top is None else top + 1

    def insert(self, key, row):
        self.tree.insert(key, encode_row(row, self.types))

    def delete(self, key):
        self.tree.delete(key)


# ----------------------------------------------------------------- executor
class Executor:
    def __init__(self, pager, catalog):
        self.pager = pager
        self.catalog = catalog

    def run(self, stmt, params):
        handler = getattr(self, "_" + type(stmt).__name__.lower(), None)
        if handler is None:
            raise ExecutionError(f"unsupported statement {type(stmt).__name__}")
        return handler(stmt, params)

    # --------------------------------------------------------------- DDL
    def _createtable(self, stmt, params):
        if stmt.if_not_exists and stmt.name in self.catalog.tables:
            return Result(message=f"table {stmt.name} already exists, skipped")
        self.catalog.create(stmt.name, stmt.columns)
        return Result(message=f"created table {stmt.name}")

    def _droptable(self, stmt, params):
        if stmt.if_exists and stmt.name not in self.catalog.tables:
            return Result(message=f"table {stmt.name} does not exist, skipped")
        self.catalog.drop(stmt.name)
        return Result(message=f"dropped table {stmt.name}")

    # --------------------------------------------------------------- DML
    def _validate(self, schema, row):
        out = []
        for col, value in zip(schema.columns, row):
            value = coerce(value, col.type, col.name)
            if value is None and col.not_null:
                raise ConstraintError(f"NOT NULL constraint failed: {schema.name}.{col.name}")
            out.append(value)
        return tuple(out)

    def _insert(self, stmt, params):
        schema = self.catalog.get(stmt.table)
        table = TableHandle(self.pager, schema)
        names = schema.column_names
        targets = stmt.columns or names
        positions = [schema.index_of(c) for c in targets]
        if len(set(positions)) != len(positions):
            raise ExecutionError("column listed twice in INSERT")
        empty = Context((), {}, params)
        pk = schema.pk_index
        for values in stmt.rows:
            if len(values) != len(targets):
                raise ExecutionError(f"expected {len(targets)} values, got {len(values)}")
            row = [None] * len(names)
            for pos, expr in zip(positions, values):
                row[pos] = evaluate(expr, empty)
            if pk is not None and row[pk] is None:
                row[pk] = table.next_key()  # INT PRIMARY KEY auto-increments
            row = self._validate(schema, row)
            key = row[pk] if pk is not None else table.next_key()
            table.insert(key, row)
        return Result(rowcount=len(stmt.rows), message=f"inserted {len(stmt.rows)} row(s)")

    def _matching(self, schema, where, params):
        table = TableHandle(self.pager, schema)
        path = plan_access(schema, where, params)
        colmap = {n: i for i, n in enumerate(schema.column_names)}
        check_columns(where, colmap)
        ctx = Context((), colmap, params)
        rows = []
        for key, row in table.scan(path):
            ctx.row = row
            if where is None or truthy(evaluate(where, ctx)):
                rows.append((key, row))
        return table, rows, colmap

    def _delete(self, stmt, params):
        schema = self.catalog.get(stmt.table)
        table, rows, _ = self._matching(schema, stmt.where, params)
        for key, _ in rows:
            table.delete(key)
        return Result(rowcount=len(rows), message=f"deleted {len(rows)} row(s)")

    def _update(self, stmt, params):
        schema = self.catalog.get(stmt.table)
        table, rows, colmap = self._matching(schema, stmt.where, params)
        assignments = [(schema.index_of(col), expr) for col, expr in stmt.assignments]
        for _, expr in assignments:
            check_columns(expr, colmap)
        ctx = Context((), colmap, params)
        updated = []
        for key, row in rows:
            ctx.row = row
            new = list(row)
            for pos, expr in assignments:
                new[pos] = evaluate(expr, ctx)
            new = self._validate(schema, new)
            new_key = table.key_for(new) if schema.pk_index is not None else key
            updated.append((key, new_key, new))
        # Delete first, then insert, so that "SET id = id + 1" cannot collide
        # with rows that are themselves about to move.
        for key, _, _ in updated:
            table.delete(key)
        for _, new_key, new in updated:
            table.insert(new_key, new)
        return Result(rowcount=len(updated), message=f"updated {len(updated)} row(s)")

    # ------------------------------------------------------------- SELECT
    def _select(self, stmt, params):
        return self._run_select(stmt, params)

    def _run_select(self, stmt, params, explain=None):
        if stmt.table:
            schema = self.catalog.get(stmt.table)
            table = TableHandle(self.pager, schema)
            colmap = {n: i for i, n in enumerate(schema.column_names)}
            path = plan_access(schema, stmt.where, params)
            source = (row for _, row in table.scan(path))
            pk_name = schema.columns[schema.pk_index].name if schema.pk_index is not None else None
        else:
            schema, colmap, path, pk_name = None, {}, None, None
            source = iter([()])

        items = []
        for item in stmt.items:
            if item.expr is None:
                if schema is None:
                    raise ExecutionError("SELECT * needs a FROM clause")
                items.extend(N.SelectItem(N.Column(n)) for n in schema.column_names)
            else:
                items.append(item)
        names = [it.alias or N.render(it.expr) for it in items]
        for expr in [stmt.where, *stmt.group_by, *(it.expr for it in items)]:
            check_columns(expr, colmap)
        for expr in [stmt.having, *(o.expr for o in stmt.order_by)]:
            check_columns(expr, colmap, set(names))

        aggregate = bool(stmt.group_by) or stmt.having is not None or \
            any(N.contains_aggregate(it.expr) for it in items)
        index_ordered = (
            not aggregate and pk_name is not None and len(stmt.order_by) == 1
            and not stmt.order_by[0].desc and isinstance(stmt.order_by[0].expr, N.Column)
            and stmt.order_by[0].expr.name == pk_name
            and stmt.order_by[0].expr.name not in {it.alias for it in items if it.alias}
        )

        if explain is not None:
            return self._explain_select(stmt, items, names, aggregate, index_ordered,
                                        path, schema, pk_name, explain)

        ctx = Context((), colmap, params)
        if stmt.where is not None:
            def filtered(rows):
                for row in rows:
                    ctx.row = row
                    if truthy(evaluate(stmt.where, ctx)):
                        yield row
            source = filtered(source)

        if aggregate:
            groups = OrderedDict()
            for row in source:
                ctx.row = row
                key = tuple(sort_key(evaluate(g, ctx)) for g in stmt.group_by)
                groups.setdefault(key, []).append(row)
            if not stmt.group_by and not groups:
                groups[()] = []
            width = len(colmap)
            contexts = [Context(rows[0] if rows else (None,) * width, colmap, params, group=rows)
                        for rows in groups.values()]
            if stmt.having is not None:
                contexts = [c for c in contexts if truthy(evaluate(stmt.having, c))]
        else:
            contexts = [Context(row, colmap, params) for row in source]

        results = []
        for c in contexts:
            values = tuple(evaluate(it.expr, c) for it in items)
            c.aliases = dict(zip(names, values))
            results.append((c, values))

        if stmt.distinct:
            seen, unique = set(), []
            for c, values in results:
                marker = tuple(sort_key(v) for v in values)
                if marker not in seen:
                    seen.add(marker)
                    unique.append((c, values))
            results = unique

        if stmt.order_by and not index_ordered:
            for item in reversed(stmt.order_by):
                expr = item.expr
                if isinstance(expr, N.Literal) and isinstance(expr.value, int):
                    pos = expr.value - 1
                    if not 0 <= pos < len(names):
                        raise ExecutionError(f"ORDER BY position {expr.value} is out of range")
                    results.sort(key=lambda r, p=pos: sort_key(r[1][p]), reverse=item.desc)
                else:
                    results.sort(key=lambda r, e=expr: sort_key(evaluate(e, r[0])), reverse=item.desc)

        rows = [values for _, values in results]
        empty = Context((), {}, params)
        offset = evaluate(stmt.offset, empty) if stmt.offset is not None else 0
        if stmt.limit is not None:
            limit = evaluate(stmt.limit, empty)
            if not isinstance(limit, int) or not isinstance(offset, int):
                raise ExecutionError("LIMIT and OFFSET must be integers")
            rows = rows[offset:offset + limit] if limit >= 0 else rows[offset:]
        return Result(columns=names, rows=rows, rowcount=len(rows))

    # ------------------------------------------------------------ EXPLAIN
    def _explain(self, stmt, params):
        inner = stmt.statement
        lines = []
        if isinstance(inner, N.Select):
            self._run_select(inner, params, explain=lines)
        elif isinstance(inner, (N.Update, N.Delete)):
            schema = self.catalog.get(inner.table)
            path = plan_access(schema, inner.where, params)
            pk_name = schema.columns[schema.pk_index].name if schema.pk_index is not None else None
            if isinstance(inner, N.Update):
                sets = ", ".join(f"{c} = {N.render(e)}" for c, e in inner.assignments)
                lines.append(f"Update {schema.name} SET {sets}")
            else:
                lines.append(f"Delete {schema.name}")
            depth = 1
            if inner.where is not None:
                lines.append("  " * depth + f"Filter ({N.render(inner.where)})")
                depth += 1
            lines.append("  " * depth + path.describe(schema.name, pk_name))
        else:
            lines.append(type(inner).__name__)
        return Result(columns=["plan"], rows=[(line,) for line in lines], rowcount=len(lines))

    def _explain_select(self, stmt, items, names, aggregate, index_ordered,
                        path, schema, pk_name, lines):
        steps = []
        if stmt.limit is not None:
            text = f"Limit {N.render(stmt.limit)}"
            if stmt.offset is not None:
                text += f" Offset {N.render(stmt.offset)}"
            steps.append(text)
        if stmt.order_by:
            order = ", ".join(N.render(o.expr) + (" DESC" if o.desc else "") for o in stmt.order_by)
            steps.append(f"Sort [{order}]" + (" (satisfied by primary-key order, skipped)" if index_ordered else ""))
        if stmt.distinct:
            steps.append("Distinct")
        steps.append(f"Project [{', '.join(names)}]")
        if stmt.having is not None:
            steps.append(f"Filter HAVING ({N.render(stmt.having)})")
        if aggregate:
            keys = ", ".join(N.render(g) for g in stmt.group_by) or "<all rows>"
            steps.append(f"HashAggregate [{keys}]")
        if stmt.where is not None:
            steps.append(f"Filter ({N.render(stmt.where)})")
        steps.append(path.describe(schema.name, pk_name) if schema else "SingleRow")
        for depth, step in enumerate(steps):
            lines.append("  " * depth + step)
        return None

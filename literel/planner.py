"""Access-path selection.

For a WHERE clause the planner looks at its top-level AND terms and collects
every comparison between the primary-key column and a constant. From these
it derives the tightest key interval:

* ``id = 7``                      -> IndexLookup (one root-to-leaf descent)
* ``id >= 10 AND id < 20``        -> IndexRangeScan (descend, then walk leaves)
* anything else                   -> FullScan

The whole WHERE clause is still evaluated on each row the access path
produces, so the planner only has to be conservative, never exact.
"""

from dataclasses import dataclass
from typing import Optional

from . import nodes as N

_FLIP = {"=": "=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}


@dataclass
class AccessPath:
    kind: str  # "full", "lookup", "range"
    lo: Optional[int] = None
    lo_incl: bool = True
    hi: Optional[int] = None
    hi_incl: bool = True

    def describe(self, table, pk_name):
        if self.kind == "full":
            return f"FullScan {table}"
        if self.kind == "lookup":
            return f"IndexLookup {table} ({pk_name} = {self.lo})"
        parts = []
        if self.lo is not None:
            parts.append(f"{pk_name} {'>=' if self.lo_incl else '>'} {self.lo}")
        if self.hi is not None:
            parts.append(f"{pk_name} {'<=' if self.hi_incl else '<'} {self.hi}")
        return f"IndexRangeScan {table} ({' AND '.join(parts)})"


def conjuncts(expr):
    if isinstance(expr, N.Binary) and expr.op == "AND":
        return conjuncts(expr.left) + conjuncts(expr.right)
    return [expr]


def _constant(expr, params):
    if isinstance(expr, N.Literal):
        value = expr.value
    elif isinstance(expr, N.Param) and expr.index < len(params):
        value = params[expr.index]
    else:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def plan_access(schema, where, params=()):
    if where is None or schema.pk_index is None:
        return AccessPath("full")
    pk = schema.columns[schema.pk_index].name
    lo = hi = None  # (value, inclusive)

    for term in conjuncts(where):
        if not isinstance(term, N.Binary) or term.op not in _FLIP:
            continue
        op, left, right = term.op, term.left, term.right
        if isinstance(right, N.Column) and right.name == pk:
            left, right, op = right, left, _FLIP[op]
        if not (isinstance(left, N.Column) and left.name == pk):
            continue
        value = _constant(right, params)
        if value is None:
            continue
        if op in ("=", ">", ">="):
            cand = (value, op != ">")
            if lo is None or cand[0] > lo[0] or (cand[0] == lo[0] and not cand[1]):
                lo = cand
        if op in ("=", "<", "<="):
            cand = (value, op != "<")
            if hi is None or cand[0] < hi[0] or (cand[0] == hi[0] and not cand[1]):
                hi = cand

    if lo is None and hi is None:
        return AccessPath("full")
    if lo and hi and lo[0] == hi[0] and lo[1] and hi[1]:
        return AccessPath("lookup", lo=lo[0], hi=lo[0])
    return AccessPath(
        "range",
        lo=lo[0] if lo else None, lo_incl=lo[1] if lo else True,
        hi=hi[0] if hi else None, hi_incl=hi[1] if hi else True,
    )

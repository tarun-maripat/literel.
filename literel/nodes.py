"""AST node definitions produced by the parser."""

from dataclasses import dataclass, field
from typing import Any, List, Optional

AGGREGATES = {"count", "sum", "avg", "min", "max"}


# ------------------------------------------------------------------ expressions
@dataclass
class Literal:
    value: Any


@dataclass
class Param:
    index: int


@dataclass
class Column:
    name: str
    table: Optional[str] = None


@dataclass
class Unary:
    op: str
    operand: Any


@dataclass
class Binary:
    op: str
    left: Any
    right: Any


@dataclass
class IsNull:
    operand: Any
    negated: bool = False


@dataclass
class Like:
    operand: Any
    pattern: Any
    negated: bool = False


@dataclass
class InList:
    operand: Any
    items: List[Any]
    negated: bool = False


@dataclass
class Func:
    name: str
    args: List[Any]
    star: bool = False

    @property
    def is_aggregate(self):
        return self.name in AGGREGATES


# ------------------------------------------------------------------- statements
@dataclass
class ColumnDef:
    name: str
    type: str
    primary_key: bool = False
    not_null: bool = False


@dataclass
class CreateTable:
    name: str
    columns: List[ColumnDef]
    if_not_exists: bool = False


@dataclass
class DropTable:
    name: str
    if_exists: bool = False


@dataclass
class Insert:
    table: str
    columns: Optional[List[str]]
    rows: List[List[Any]]


@dataclass
class SelectItem:
    expr: Any  # None means '*'
    alias: Optional[str] = None


@dataclass
class OrderItem:
    expr: Any
    desc: bool = False


@dataclass
class Select:
    items: List[SelectItem]
    table: Optional[str] = None
    where: Any = None
    group_by: List[Any] = field(default_factory=list)
    having: Any = None
    order_by: List[OrderItem] = field(default_factory=list)
    limit: Any = None
    offset: Any = None
    distinct: bool = False


@dataclass
class Update:
    table: str
    assignments: List[tuple]
    where: Any = None


@dataclass
class Delete:
    table: str
    where: Any = None


@dataclass
class Begin:
    pass


@dataclass
class Commit:
    pass


@dataclass
class Rollback:
    pass


@dataclass
class Explain:
    statement: Any


# --------------------------------------------------------------------- helpers
_PRECEDENCE = {"OR": 1, "AND": 2, "=": 4, "!=": 4, "<": 4, "<=": 4, ">": 4, ">=": 4,
               "+": 5, "-": 5, "||": 5, "*": 6, "/": 6, "%": 6}


def render(expr):
    """Turn an expression back into SQL text (used for headers and EXPLAIN)."""
    if isinstance(expr, Literal):
        if expr.value is None:
            return "NULL"
        if isinstance(expr.value, str):
            return "'" + expr.value.replace("'", "''") + "'"
        return repr(expr.value)
    if isinstance(expr, Param):
        return "?"
    if isinstance(expr, Column):
        return f"{expr.table}.{expr.name}" if expr.table else expr.name
    if isinstance(expr, Unary):
        sep = " " if expr.op == "NOT" else ""
        return f"{expr.op}{sep}{_wrap(expr.operand, 7)}"
    if isinstance(expr, Binary):
        prec = _PRECEDENCE[expr.op]
        return f"{_wrap(expr.left, prec)} {expr.op} {_wrap(expr.right, prec + 1)}"
    if isinstance(expr, IsNull):
        return f"{render(expr.operand)} IS {'NOT ' if expr.negated else ''}NULL"
    if isinstance(expr, Like):
        return f"{render(expr.operand)} {'NOT ' if expr.negated else ''}LIKE {render(expr.pattern)}"
    if isinstance(expr, InList):
        items = ", ".join(render(i) for i in expr.items)
        return f"{render(expr.operand)} {'NOT ' if expr.negated else ''}IN ({items})"
    if isinstance(expr, Func):
        inner = "*" if expr.star else ", ".join(render(a) for a in expr.args)
        return f"{expr.name.upper()}({inner})"
    return str(expr)


def _wrap(expr, min_prec):
    text = render(expr)
    if isinstance(expr, Binary) and _PRECEDENCE[expr.op] < min_prec:
        return f"({text})"
    return text


def contains_aggregate(expr):
    if isinstance(expr, Func):
        return expr.is_aggregate or any(contains_aggregate(a) for a in expr.args)
    if isinstance(expr, Unary):
        return contains_aggregate(expr.operand)
    if isinstance(expr, Binary):
        return contains_aggregate(expr.left) or contains_aggregate(expr.right)
    if isinstance(expr, (IsNull,)):
        return contains_aggregate(expr.operand)
    if isinstance(expr, Like):
        return contains_aggregate(expr.operand) or contains_aggregate(expr.pattern)
    if isinstance(expr, InList):
        return contains_aggregate(expr.operand) or any(contains_aggregate(i) for i in expr.items)
    return False

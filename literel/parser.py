"""Recursive-descent parser: SQL text -> AST (see nodes.py).

Operator precedence, lowest first::

    OR < AND < NOT < comparison (= != < <= > >= IS LIKE IN BETWEEN)
       < additive (+ - ||) < multiplicative (* / %) < unary (-) < primary
"""

from . import nodes as N
from .errors import SQLSyntaxError
from .lexer import tokenize

COMPARISON_OPS = {"=": "=", "==": "=", "!=": "!=", "<>": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


def parse(sql):
    """Parse one or more ';'-separated statements. Returns (statements, n_params)."""
    parser = Parser(sql)
    return parser.parse_script(), parser.n_params


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0
        self.n_params = 0

    # ---------------------------------------------------------- token helpers
    def peek(self, offset=0):
        return self.tokens[min(self.pos + offset, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def check(self, kind, value=None, offset=0):
        tok = self.peek(offset)
        return tok.kind == kind and (value is None or tok.value == value)

    def accept(self, kind, value=None):
        if self.check(kind, value):
            return self.advance()
        return None

    def keyword(self, *words):
        for word in words:
            if self.check("KEYWORD", word):
                return self.advance().value
        return None

    def expect(self, kind, value=None):
        if self.check(kind, value):
            return self.advance()
        wanted = value if value is not None else kind.lower()
        self.error(f"expected {wanted}")

    def expect_keyword(self, word):
        return self.expect("KEYWORD", word)

    def identifier(self):
        return self.expect("IDENT").value

    def error(self, message):
        tok = self.peek()
        near = "end of input" if tok.kind == "EOF" else repr(self.sql[tok.pos:tok.pos + 15].split()[0])
        raise SQLSyntaxError(f"{message} near {near} (position {tok.pos})")

    # ------------------------------------------------------------- statements
    def parse_script(self):
        statements = []
        while not self.check("EOF"):
            if self.accept("OP", ";"):
                continue
            statements.append(self.statement())
            if not self.check("EOF"):
                self.expect("OP", ";")
        if not statements:
            raise SQLSyntaxError("empty statement")
        return statements

    def statement(self):
        if self.keyword("EXPLAIN"):
            return N.Explain(self.statement())
        tok = self.peek()
        handlers = {
            "SELECT": self.select, "INSERT": self.insert, "CREATE": self.create,
            "DROP": self.drop, "UPDATE": self.update, "DELETE": self.delete,
        }
        if tok.kind == "KEYWORD" and tok.value in handlers:
            return handlers[tok.value]()
        if self.keyword("BEGIN"):
            self.keyword("TRANSACTION")
            return N.Begin()
        if self.keyword("COMMIT"):
            self.keyword("TRANSACTION")
            return N.Commit()
        if self.keyword("ROLLBACK"):
            self.keyword("TRANSACTION")
            return N.Rollback()
        self.error("expected a statement")

    def create(self):
        self.expect_keyword("CREATE")
        self.expect_keyword("TABLE")
        if_not_exists = False
        if self.keyword("IF"):
            self.expect_keyword("NOT")
            self.expect_keyword("EXISTS")
            if_not_exists = True
        name = self.identifier()
        self.expect("OP", "(")
        columns, table_pk = [], None
        while True:
            if self.keyword("PRIMARY"):
                self.expect_keyword("KEY")
                self.expect("OP", "(")
                table_pk = self.identifier()
                self.expect("OP", ")")
            else:
                columns.append(self.column_def())
            if not self.accept("OP", ","):
                break
        self.expect("OP", ")")
        if table_pk is not None:
            matches = [c for c in columns if c.name == table_pk]
            if not matches:
                raise SQLSyntaxError(f"PRIMARY KEY column {table_pk!r} is not defined")
            matches[0].primary_key = True
        return N.CreateTable(name, columns, if_not_exists)

    def column_def(self):
        name = self.identifier()
        type_name = self.expect("IDENT").value
        if self.accept("OP", "("):  # VARCHAR(255) and friends: size is ignored
            self.expect("INT")
            self.expect("OP", ")")
        col = N.ColumnDef(name, type_name)
        while True:
            if self.keyword("PRIMARY"):
                self.expect_keyword("KEY")
                col.primary_key = True
            elif self.keyword("NOT"):
                self.expect_keyword("NULL")
                col.not_null = True
            else:
                return col

    def drop(self):
        self.expect_keyword("DROP")
        self.expect_keyword("TABLE")
        if_exists = False
        if self.keyword("IF"):
            self.expect_keyword("EXISTS")
            if_exists = True
        return N.DropTable(self.identifier(), if_exists)

    def insert(self):
        self.expect_keyword("INSERT")
        self.expect_keyword("INTO")
        table = self.identifier()
        columns = None
        if self.accept("OP", "("):
            columns = [self.identifier()]
            while self.accept("OP", ","):
                columns.append(self.identifier())
            self.expect("OP", ")")
        self.expect_keyword("VALUES")
        rows = []
        while True:
            self.expect("OP", "(")
            rows.append(self.expr_list())
            self.expect("OP", ")")
            if not self.accept("OP", ","):
                break
        return N.Insert(table, columns, rows)

    def select(self):
        self.expect_keyword("SELECT")
        stmt = N.Select(items=[], distinct=bool(self.keyword("DISTINCT")))
        while True:
            if self.accept("OP", "*"):
                stmt.items.append(N.SelectItem(None))
            else:
                expr = self.expr()
                alias = None
                if self.keyword("AS"):
                    alias = self.identifier()
                elif self.check("IDENT"):
                    alias = self.advance().value
                stmt.items.append(N.SelectItem(expr, alias))
            if not self.accept("OP", ","):
                break
        if self.keyword("FROM"):
            stmt.table = self.identifier()
        if self.keyword("WHERE"):
            stmt.where = self.expr()
        if self.keyword("GROUP"):
            self.expect_keyword("BY")
            stmt.group_by = self.expr_list()
        if self.keyword("HAVING"):
            stmt.having = self.expr()
        if self.keyword("ORDER"):
            self.expect_keyword("BY")
            while True:
                expr = self.expr()
                desc = self.keyword("ASC", "DESC") == "DESC"
                stmt.order_by.append(N.OrderItem(expr, desc))
                if not self.accept("OP", ","):
                    break
        if self.keyword("LIMIT"):
            stmt.limit = self.expr()
            if self.keyword("OFFSET"):
                stmt.offset = self.expr()
        return stmt

    def update(self):
        self.expect_keyword("UPDATE")
        table = self.identifier()
        self.expect_keyword("SET")
        assignments = []
        while True:
            column = self.identifier()
            self.expect("OP", "=")
            assignments.append((column, self.expr()))
            if not self.accept("OP", ","):
                break
        where = self.expr() if self.keyword("WHERE") else None
        return N.Update(table, assignments, where)

    def delete(self):
        self.expect_keyword("DELETE")
        self.expect_keyword("FROM")
        table = self.identifier()
        where = self.expr() if self.keyword("WHERE") else None
        return N.Delete(table, where)

    # ------------------------------------------------------------ expressions
    def expr_list(self):
        items = [self.expr()]
        while self.accept("OP", ","):
            items.append(self.expr())
        return items

    def expr(self):
        return self.or_expr()

    def or_expr(self):
        left = self.and_expr()
        while self.keyword("OR"):
            left = N.Binary("OR", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.keyword("AND"):
            left = N.Binary("AND", left, self.not_expr())
        return left

    def not_expr(self):
        if self.keyword("NOT"):
            return N.Unary("NOT", self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        while True:
            tok = self.peek()
            if tok.kind == "OP" and tok.value in COMPARISON_OPS:
                self.advance()
                left = N.Binary(COMPARISON_OPS[tok.value], left, self.additive())
                continue
            if self.keyword("IS"):
                negated = bool(self.keyword("NOT"))
                self.expect_keyword("NULL")
                left = N.IsNull(left, negated)
                continue
            negated = False
            if self.check("KEYWORD", "NOT") and self.peek(1).kind == "KEYWORD" and \
                    self.peek(1).value in ("LIKE", "IN", "BETWEEN"):
                self.advance()
                negated = True
            if self.keyword("LIKE"):
                left = N.Like(left, self.additive(), negated)
            elif self.keyword("IN"):
                self.expect("OP", "(")
                items = self.expr_list()
                self.expect("OP", ")")
                left = N.InList(left, items, negated)
            elif self.keyword("BETWEEN"):
                low = self.additive()
                self.expect_keyword("AND")
                high = self.additive()
                # Desugar so the planner sees ordinary range predicates.
                node = N.Binary("AND", N.Binary(">=", left, low), N.Binary("<=", left, high))
                left = N.Unary("NOT", node) if negated else node
            else:
                return left

    def additive(self):
        left = self.multiplicative()
        while self.check("OP", "+") or self.check("OP", "-") or self.check("OP", "||"):
            op = self.advance().value
            left = N.Binary(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.check("OP", "*") or self.check("OP", "/") or self.check("OP", "%"):
            op = self.advance().value
            left = N.Binary(op, left, self.unary())
        return left

    def unary(self):
        if self.accept("OP", "-"):
            operand = self.unary()
            if isinstance(operand, N.Literal) and isinstance(operand.value, (int, float)) \
                    and not isinstance(operand.value, bool):
                return N.Literal(-operand.value)
            return N.Unary("-", operand)
        if self.accept("OP", "+"):
            return self.unary()
        return self.primary()

    def primary(self):
        tok = self.peek()
        if tok.kind in ("INT", "REAL", "STRING"):
            self.advance()
            return N.Literal(tok.value)
        if tok.kind == "PARAM":
            self.advance()
            self.n_params += 1
            return N.Param(self.n_params - 1)
        if self.keyword("NULL"):
            return N.Literal(None)
        if self.keyword("TRUE"):
            return N.Literal(1)
        if self.keyword("FALSE"):
            return N.Literal(0)
        if self.accept("OP", "("):
            inner = self.expr()
            self.expect("OP", ")")
            return inner
        if tok.kind == "IDENT":
            name = self.advance().value
            if self.accept("OP", "("):
                if self.accept("OP", "*"):
                    self.expect("OP", ")")
                    if name != "count":
                        raise SQLSyntaxError(f"{name.upper()}(*) is not valid")
                    return N.Func(name, [], star=True)
                args = [] if self.check("OP", ")") else self.expr_list()
                self.expect("OP", ")")
                return N.Func(name, args)
            if self.accept("OP", "."):
                return N.Column(self.identifier(), table=name)
            return N.Column(name)
        self.error("expected an expression")

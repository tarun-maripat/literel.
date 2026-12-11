"""Tokenizer for the supported SQL dialect."""

from dataclasses import dataclass
from typing import Any

from .errors import SQLSyntaxError

KEYWORDS = {
    "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "CREATE", "TABLE",
    "DROP", "PRIMARY", "KEY", "NOT", "NULL", "AND", "OR", "IS", "LIKE", "IN",
    "BETWEEN", "UPDATE", "SET", "DELETE", "ORDER", "BY", "ASC", "DESC",
    "LIMIT", "OFFSET", "GROUP", "HAVING", "AS", "DISTINCT", "BEGIN", "COMMIT",
    "ROLLBACK", "EXPLAIN", "IF", "EXISTS", "TRUE", "FALSE", "TRANSACTION",
}

TWO_CHAR_OPS = {"<=", ">=", "!=", "<>", "||", "=="}
ONE_CHAR_OPS = set("=<>+-*/%(),;.")


@dataclass
class Token:
    kind: str  # KEYWORD, IDENT, INT, REAL, STRING, OP, PARAM, EOF
    value: Any
    pos: int


def tokenize(sql):
    tokens, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end == -1 else end + 1
        elif ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            word = sql[start:i]
            upper = word.upper()
            if upper in KEYWORDS:
                tokens.append(Token("KEYWORD", upper, start))
            else:
                tokens.append(Token("IDENT", word.lower(), start))
        elif ch.isdigit() or (ch == "." and i + 1 < n and sql[i + 1].isdigit()):
            start = i
            while i < n and sql[i].isdigit():
                i += 1
            is_real = False
            if i < n and sql[i] == ".":
                is_real = True
                i += 1
                while i < n and sql[i].isdigit():
                    i += 1
            if i < n and sql[i] in "eE":
                j = i + 1
                if j < n and sql[j] in "+-":
                    j += 1
                if j < n and sql[j].isdigit():
                    is_real = True
                    i = j
                    while i < n and sql[i].isdigit():
                        i += 1
            text = sql[start:i]
            tokens.append(Token("REAL", float(text), start) if is_real else Token("INT", int(text), start))
        elif ch in "'\"":
            start, quote, chars = i, ch, []
            i += 1
            while True:
                if i >= n:
                    what = "string" if quote == "'" else "identifier"
                    raise SQLSyntaxError(f"unterminated {what} at position {start}")
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        chars.append(quote)
                        i += 2
                        continue
                    i += 1
                    break
                chars.append(sql[i])
                i += 1
            text = "".join(chars)
            tokens.append(Token("STRING", text, start) if quote == "'" else Token("IDENT", text, start))
        elif ch == "?":
            tokens.append(Token("PARAM", None, i))
            i += 1
        elif sql[i:i + 2] in TWO_CHAR_OPS:
            tokens.append(Token("OP", sql[i:i + 2], i))
            i += 2
        elif ch in ONE_CHAR_OPS:
            tokens.append(Token("OP", ch, i))
            i += 1
        else:
            raise SQLSyntaxError(f"unexpected character {ch!r} at position {i}")
    tokens.append(Token("EOF", None, n))
    return tokens

"""Interactive shell: ``python -m literel [file.db]``."""

import argparse
import sys
import time

from .database import Database
from .errors import LiteRelError

HELP = """\
Statements end with ';' and may span several lines.
Meta commands:
  .tables            list tables
  .schema [TABLE]    show CREATE TABLE statements
  .stats on|off      show pages touched and time per statement
  .help              show this message
  .exit              quit
"""


def format_value(value):
    if value is None:
        return "NULL"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def format_table(columns, rows):
    cells = [[format_value(v) for v in row] for row in rows]
    widths = [len(c) for c in columns]
    for row in cells:
        for i, text in enumerate(row):
            widths[i] = max(widths[i], len(text))
    line = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    out = [line, "| " + " | ".join(c.ljust(w) for c, w in zip(columns, widths)) + " |", line]
    for row in cells:
        out.append("| " + " | ".join(t.ljust(w) for t, w in zip(row, widths)) + " |")
    out.append(line)
    return "\n".join(out)


def print_result(result, out=sys.stdout):
    if result.columns:
        if result.columns == ["plan"]:
            print("\n".join(r[0] for r in result.rows), file=out)
        else:
            print(format_table(result.columns, result.rows), file=out)
            print(f"({len(result.rows)} row{'s' if len(result.rows) != 1 else ''})", file=out)
    elif result.message:
        print(result.message, file=out)


class Shell:
    def __init__(self, db, out=sys.stdout):
        self.db = db
        self.out = out
        self.show_stats = False

    def meta(self, line):
        parts = line.split()
        cmd = parts[0].lower()
        if cmd in (".exit", ".quit"):
            return False
        if cmd == ".help":
            print(HELP, file=self.out)
        elif cmd == ".tables":
            print("\n".join(self.db.tables()) or "(no tables)", file=self.out)
        elif cmd == ".schema":
            names = parts[1:] or self.db.tables()
            for name in names:
                try:
                    print(self.db.schema(name.lower()), file=self.out)
                except LiteRelError as exc:
                    print(f"error: {exc}", file=self.out)
        elif cmd == ".stats":
            self.show_stats = len(parts) < 2 or parts[1].lower() == "on"
            print(f"stats {'on' if self.show_stats else 'off'}", file=self.out)
        else:
            print(f"unknown command {cmd}; try .help", file=self.out)
        return True

    def run_sql(self, sql):
        started = time.perf_counter()
        try:
            result = self.db.execute(sql)
        except LiteRelError as exc:
            print(f"error: {exc}", file=self.out)
            return
        print_result(result, self.out)
        if self.show_stats:
            ms = (time.perf_counter() - started) * 1000
            print(f"-- {result.pages_read} page reads, {ms:.2f} ms", file=self.out)

    def loop(self):
        try:
            import readline  # noqa: F401  (line editing where available)
        except ImportError:
            pass
        print("LiteRel shell. Type .help for help.", file=self.out)
        buffer = []
        while True:
            try:
                line = input("...> " if buffer else "literel> ")
            except (EOFError, KeyboardInterrupt):
                print(file=self.out)
                break
            if not buffer and line.strip().startswith("."):
                if not self.meta(line.strip()):
                    break
                continue
            buffer.append(line)
            if line.rstrip().endswith(";"):
                self.run_sql("\n".join(buffer))
                buffer = []


def main(argv=None):
    parser = argparse.ArgumentParser(prog="literel", description="LiteRel SQL shell")
    parser.add_argument("database", nargs="?", default=":memory:", help="database file (default: in-memory)")
    parser.add_argument("-c", "--command", help="run SQL and exit")
    args = parser.parse_args(argv)
    with Database(args.database) as db:
        shell = Shell(db)
        if args.command:
            try:
                print_result(db.execute(args.command))
            except LiteRelError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            return 0
        shell.loop()
    return 0

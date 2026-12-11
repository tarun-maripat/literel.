"""System catalog: table schemas, stored in their own B+ tree (page 1)."""

import json
from dataclasses import dataclass, field
from typing import List

from .btree import BTree
from .errors import CatalogError
from .record import INT, normalize_type

CATALOG_ROOT = 1


@dataclass
class ColumnInfo:
    name: str
    type: str
    primary_key: bool = False
    not_null: bool = False


@dataclass
class TableSchema:
    id: int
    name: str
    root: int
    columns: List[ColumnInfo] = field(default_factory=list)

    @property
    def pk_index(self):
        for i, col in enumerate(self.columns):
            if col.primary_key:
                return i
        return None

    @property
    def types(self):
        return [c.type for c in self.columns]

    @property
    def column_names(self):
        return [c.name for c in self.columns]

    def index_of(self, name):
        for i, col in enumerate(self.columns):
            if col.name == name:
                return i
        raise CatalogError(f"no column {name!r} in table {self.name!r}")

    def to_json(self):
        return json.dumps({
            "name": self.name, "root": self.root,
            "columns": [vars(c) for c in self.columns],
        }).encode()

    @classmethod
    def from_json(cls, table_id, raw):
        data = json.loads(raw)
        return cls(table_id, data["name"], data["root"], [ColumnInfo(**c) for c in data["columns"]])

    def to_sql(self):
        cols = []
        for c in self.columns:
            text = f"{c.name} {c.type}"
            if c.primary_key:
                text += " PRIMARY KEY"
            if c.not_null and not c.primary_key:
                text += " NOT NULL"
            cols.append(text)
        return f"CREATE TABLE {self.name} ({', '.join(cols)});"


class Catalog:
    def __init__(self, pager):
        self.pager = pager
        self.tree = BTree(pager, CATALOG_ROOT)
        self.tables = {}
        self.reload()

    def reload(self):
        self.tables = {}
        for table_id, raw in self.tree.scan():
            schema = TableSchema.from_json(table_id, raw)
            self.tables[schema.name] = schema

    def get(self, name):
        try:
            return self.tables[name]
        except KeyError:
            raise CatalogError(f"no such table: {name}") from None

    def create(self, name, column_defs):
        if name in self.tables:
            raise CatalogError(f"table {name!r} already exists")
        if not column_defs:
            raise CatalogError("a table needs at least one column")
        columns, seen = [], set()
        for d in column_defs:
            if d.name in seen:
                raise CatalogError(f"duplicate column name {d.name!r}")
            seen.add(d.name)
            col_type = normalize_type(d.type)
            if d.primary_key and col_type != INT:
                raise CatalogError("PRIMARY KEY must be an INT column")
            columns.append(ColumnInfo(d.name, col_type, d.primary_key, d.not_null or d.primary_key))
        if sum(c.primary_key for c in columns) > 1:
            raise CatalogError("only one PRIMARY KEY column is allowed")
        table_id = (self.tree.max_key() or 0) + 1
        root = BTree.create(self.pager).root
        schema = TableSchema(table_id, name, root, columns)
        self.tree.insert(table_id, schema.to_json())
        self.tables[name] = schema
        return schema

    def drop(self, name):
        schema = self.get(name)
        BTree(self.pager, schema.root).destroy()
        self.tree.delete(schema.id)
        del self.tables[name]

"""LiteRel - a small relational database engine written from scratch."""

from .database import Database, connect
from .errors import (CatalogError, ConstraintError, ExecutionError, LiteRelError,
                     SQLSyntaxError, StorageError)
from .executor import Result

__version__ = "0.1.0"
__all__ = [
    "Database", "connect", "Result", "LiteRelError", "SQLSyntaxError",
    "CatalogError", "ConstraintError", "ExecutionError", "StorageError",
]

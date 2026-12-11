"""Exception hierarchy for LiteRel."""


class LiteRelError(Exception):
    """Base class for every error raised by the engine."""


class SQLSyntaxError(LiteRelError):
    """The SQL text could not be tokenized or parsed."""


class CatalogError(LiteRelError):
    """A table is missing, already exists, or has an invalid definition."""


class ConstraintError(LiteRelError):
    """A PRIMARY KEY, NOT NULL or type constraint was violated."""


class ExecutionError(LiteRelError):
    """A statement failed while it was being executed."""


class StorageError(LiteRelError):
    """The database file is corrupt or a page operation failed."""


class SimulatedCrash(StorageError):
    """Raised by the pager's fault-injection hook (used only by tests)."""

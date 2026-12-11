"""Binary row encoding.

A row is stored as::

    [null bitmap: ceil(n/8) bytes][value 0][value 1]...

where NULL values take no space beyond their bit, INT is an 8-byte signed
integer, REAL an 8-byte IEEE-754 double and TEXT a 2-byte length followed by
UTF-8 bytes.
"""

import struct

from .errors import ConstraintError, StorageError

INT, REAL, TEXT = "INT", "REAL", "TEXT"

TYPE_ALIASES = {
    "INT": INT, "INTEGER": INT, "BIGINT": INT, "SMALLINT": INT,
    "REAL": REAL, "FLOAT": REAL, "DOUBLE": REAL, "NUMERIC": REAL,
    "TEXT": TEXT, "VARCHAR": TEXT, "CHAR": TEXT, "STRING": TEXT,
}

INT_MIN, INT_MAX = -(2 ** 63), 2 ** 63 - 1

_I64 = struct.Struct("<q")
_F64 = struct.Struct("<d")
_U16 = struct.Struct("<H")


def normalize_type(name):
    try:
        return TYPE_ALIASES[name.upper()]
    except KeyError:
        raise ConstraintError(f"unknown column type {name!r}") from None


def coerce(value, col_type, col_name):
    """Check *value* against *col_type*, converting where SQL allows it."""
    if value is None:
        return None
    if col_type == INT:
        if isinstance(value, bool) or not isinstance(value, int):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            else:
                raise ConstraintError(f"column {col_name!r} expects INT, got {value!r}")
        if not INT_MIN <= value <= INT_MAX:
            raise ConstraintError(f"integer out of range for column {col_name!r}")
        return value
    if col_type == REAL:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConstraintError(f"column {col_name!r} expects REAL, got {value!r}")
        return float(value)
    if not isinstance(value, str):
        raise ConstraintError(f"column {col_name!r} expects TEXT, got {value!r}")
    return value


def encode_row(values, types):
    bitmap = bytearray((len(types) + 7) // 8)
    parts = []
    for i, (value, col_type) in enumerate(zip(values, types)):
        if value is None:
            bitmap[i // 8] |= 1 << (i % 8)
        elif col_type == INT:
            parts.append(_I64.pack(value))
        elif col_type == REAL:
            parts.append(_F64.pack(value))
        else:
            raw = value.encode("utf-8")
            if len(raw) > 0xFFFF:
                raise ConstraintError("TEXT value too long")
            parts.append(_U16.pack(len(raw)) + raw)
    return bytes(bitmap) + b"".join(parts)


def decode_row(data, types):
    offset = (len(types) + 7) // 8
    out = []
    try:
        for i, col_type in enumerate(types):
            if data[i // 8] >> (i % 8) & 1:
                out.append(None)
            elif col_type == INT:
                out.append(_I64.unpack_from(data, offset)[0])
                offset += 8
            elif col_type == REAL:
                out.append(_F64.unpack_from(data, offset)[0])
                offset += 8
            else:
                (length,) = _U16.unpack_from(data, offset)
                offset += 2
                out.append(bytes(data[offset:offset + length]).decode("utf-8"))
                offset += length
    except (struct.error, IndexError, UnicodeDecodeError) as exc:
        raise StorageError(f"corrupt row record: {exc}") from None
    return tuple(out)

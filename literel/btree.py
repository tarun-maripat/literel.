"""A disk-backed B+ tree keyed by 64-bit integers.

Page layouts (little-endian)::

    leaf:      [type=1:u8][n:u16][next_leaf:u32] then n x [key:i64][len:u16][payload]
    internal:  [type=2:u8][n:u16][child0:u32]    then n x [key:i64][child:u32]

``keys[i]`` of an internal node is the smallest key stored under
``children[i + 1]``. Leaves are chained left-to-right through ``next_leaf``,
so a range scan descends once and then walks the leaf level.

Nodes split when their encoded size exceeds a page. Leaf splits are balanced
by bytes (rows have variable length), internal splits by entry count. The
root page number never changes: when the root splits, its contents move to
two fresh pages and the root becomes their parent.

Deletion removes the cell but does not merge under-full nodes. This keeps the
code simple and is the same trade-off several production engines make;
scans skip empty leaves.
"""

import struct
from bisect import bisect_left, bisect_right

from .errors import ConstraintError, StorageError
from .pager import PAGE_SIZE

LEAF, INTERNAL = 1, 2
_LEAF_HEAD = struct.Struct("<BHI")
_INTERNAL_HEAD = struct.Struct("<BHI")
_LEAF_CELL = struct.Struct("<qH")
_INTERNAL_CELL = struct.Struct("<qI")

# The largest payload for which a byte-balanced split always yields two
# halves that each fit in a page (see the split proof in the README).
MAX_PAYLOAD = 1200


class Leaf:
    __slots__ = ("keys", "values", "next")

    def __init__(self, keys=None, values=None, next_leaf=0):
        self.keys = keys or []
        self.values = values or []
        self.next = next_leaf

    def size(self):
        return _LEAF_HEAD.size + sum(_LEAF_CELL.size + len(v) for v in self.values)

    def encode(self):
        out = bytearray(_LEAF_HEAD.pack(LEAF, len(self.keys), self.next))
        for key, value in zip(self.keys, self.values):
            out += _LEAF_CELL.pack(key, len(value)) + value
        return bytes(out)


class Internal:
    __slots__ = ("keys", "children")

    def __init__(self, keys, children):
        self.keys = keys
        self.children = children

    def size(self):
        return _INTERNAL_HEAD.size + _INTERNAL_CELL.size * len(self.keys)

    def encode(self):
        out = bytearray(_INTERNAL_HEAD.pack(INTERNAL, len(self.keys), self.children[0]))
        for key, child in zip(self.keys, self.children[1:]):
            out += _INTERNAL_CELL.pack(key, child)
        return bytes(out)


def decode(data):
    kind, count, extra = _LEAF_HEAD.unpack_from(data)
    offset = _LEAF_HEAD.size
    if kind == LEAF:
        node = Leaf(next_leaf=extra)
        for _ in range(count):
            key, length = _LEAF_CELL.unpack_from(data, offset)
            offset += _LEAF_CELL.size
            node.keys.append(key)
            node.values.append(bytes(data[offset:offset + length]))
            offset += length
        return node
    if kind == INTERNAL:
        keys, children = [], [extra]
        for _ in range(count):
            key, child = _INTERNAL_CELL.unpack_from(data, offset)
            offset += _INTERNAL_CELL.size
            keys.append(key)
            children.append(child)
        return Internal(keys, children)
    raise StorageError(f"unknown node type {kind}")


class BTree:
    def __init__(self, pager, root):
        self.pager = pager
        self.root = root

    @classmethod
    def create(cls, pager):
        root = pager.allocate()
        pager.put(root, Leaf().encode())
        return cls(pager, root)

    # ----------------------------------------------------------------- reads
    def _load(self, pgno):
        return decode(self.pager.get(pgno))

    def _store(self, pgno, node):
        self.pager.put(pgno, node.encode())

    def _descend(self, key):
        """Walk to the leaf that holds *key* (leftmost leaf if key is None)."""
        path = []
        pgno = self.root
        node = self._load(pgno)
        while isinstance(node, Internal):
            idx = 0 if key is None else bisect_right(node.keys, key)
            path.append((pgno, node, idx))
            pgno = node.children[idx]
            node = self._load(pgno)
        return pgno, node, path

    def search(self, key):
        _, leaf, _ = self._descend(key)
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            return leaf.values[idx]
        return None

    def scan(self, lo=None, hi=None, lo_incl=True, hi_incl=True):
        """Yield ``(key, payload)`` in key order within the given bounds."""
        _, leaf, _ = self._descend(lo)
        while True:
            for key, value in zip(leaf.keys, leaf.values):
                if lo is not None and (key < lo or (key == lo and not lo_incl)):
                    continue
                if hi is not None and (key > hi or (key == hi and not hi_incl)):
                    return
                yield key, value
            if not leaf.next:
                return
            leaf = self._load(leaf.next)

    def max_key(self):
        def walk(pgno):
            node = self._load(pgno)
            if isinstance(node, Leaf):
                return node.keys[-1] if node.keys else None
            for child in reversed(node.children):
                found = walk(child)
                if found is not None:
                    return found
            return None

        return walk(self.root)

    def depth(self):
        levels, node = 1, self._load(self.root)
        while isinstance(node, Internal):
            node = self._load(node.children[0])
            levels += 1
        return levels

    # ---------------------------------------------------------------- writes
    def insert(self, key, value, replace=False):
        if len(value) > MAX_PAYLOAD:
            raise ConstraintError(f"row too large ({len(value)} bytes, max {MAX_PAYLOAD})")
        pgno, leaf, path = self._descend(key)
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            if not replace:
                raise ConstraintError(f"duplicate primary key {key}")
            leaf.values[idx] = value
        else:
            leaf.keys.insert(idx, key)
            leaf.values.insert(idx, value)

        if leaf.size() <= PAGE_SIZE:
            self._store(pgno, leaf)
            return

        split = self._balanced_split(leaf)
        right = Leaf(leaf.keys[split:], leaf.values[split:], leaf.next)
        left = Leaf(leaf.keys[:split], leaf.values[:split])
        if not path:  # the root is a leaf: grow the tree by one level
            left_pg, right_pg = self.pager.allocate(), self.pager.allocate()
            left.next = right_pg
            self._store(left_pg, left)
            self._store(right_pg, right)
            self._store(self.root, Internal([right.keys[0]], [left_pg, right_pg]))
            return
        right_pg = self.pager.allocate()
        left.next = right_pg
        self._store(pgno, left)
        self._store(right_pg, right)
        self._insert_into_parent(path, right.keys[0], right_pg)

    @staticmethod
    def _balanced_split(leaf):
        sizes = [_LEAF_CELL.size + len(v) for v in leaf.values]
        half, running = sum(sizes) / 2, 0
        for idx, size in enumerate(sizes):
            running += size
            if running >= half:
                return max(1, min(idx + 1, len(sizes) - 1))
        return len(sizes) - 1

    def _insert_into_parent(self, path, separator, new_child):
        pgno, node, idx = path.pop()
        node.keys.insert(idx, separator)
        node.children.insert(idx + 1, new_child)
        if node.size() <= PAGE_SIZE:
            self._store(pgno, node)
            return
        mid = len(node.keys) // 2
        promoted = node.keys[mid]
        left = Internal(node.keys[:mid], node.children[:mid + 1])
        right = Internal(node.keys[mid + 1:], node.children[mid + 1:])
        if not path:  # splitting the root
            left_pg, right_pg = self.pager.allocate(), self.pager.allocate()
            self._store(left_pg, left)
            self._store(right_pg, right)
            self._store(self.root, Internal([promoted], [left_pg, right_pg]))
            return
        right_pg = self.pager.allocate()
        self._store(pgno, left)
        self._store(right_pg, right)
        self._insert_into_parent(path, promoted, right_pg)

    def delete(self, key):
        pgno, leaf, _ = self._descend(key)
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            del leaf.keys[idx]
            del leaf.values[idx]
            self._store(pgno, leaf)
            return True
        return False

    def destroy(self):
        """Return every page of the tree, the root included, to the free list."""
        def walk(pgno):
            node = self._load(pgno)
            if isinstance(node, Internal):
                for child in node.children:
                    walk(child)
            self.pager.free(pgno)

        walk(self.root)

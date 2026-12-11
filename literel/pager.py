"""Page cache, free list and crash-safe commits.

The database file is a sequence of fixed-size pages. Page 0 holds the file
header; every other page belongs to a B+ tree or to the free list.

Changes are buffered in memory (``dirty``) until :meth:`Pager.commit`. A
commit uses a *rollback journal*:

1. the original contents of every page about to be overwritten are written
   to ``<db>-journal`` together with a CRC32 checksum, and fsync'd;
2. the new pages are written to the database file and fsync'd;
3. the journal is deleted - this is the commit point.

If the process dies during step 2, the next open finds a valid journal and
copies the original pages back, so the database is never left half-written.
A journal whose checksum does not match was never finished, which means the
database file had not been touched yet, so it is simply discarded.
"""

import io
import os
import struct
import zlib
from collections import OrderedDict

from .errors import SimulatedCrash, StorageError

PAGE_SIZE = 4096
MAGIC = b"LITEREL\x00"
VERSION = 1
_HEADER = struct.Struct("<8sIII")  # magic, version, page_count, freelist head
_JOURNAL_MAGIC = b"LRJ1"
_JOURNAL_HEAD = struct.Struct("<4sII")  # magic, original page count, entries
_U32 = struct.Struct("<I")


class Pager:
    def __init__(self, path=":memory:", cache_size=256):
        self.path = path
        self.in_memory = path == ":memory:"
        self.journal_path = None if self.in_memory else path + "-journal"
        self.cache_size = cache_size
        self.cache = OrderedDict()
        self.dirty = {}
        self.stats = {"page_reads": 0, "disk_reads": 0, "disk_writes": 0, "commits": 0}
        self._fail_after_writes = None  # fault injection for crash tests

        if self.in_memory:
            self.file = io.BytesIO()
            exists = False
        else:
            self._recover()
            exists = os.path.exists(path) and os.path.getsize(path) > 0
            self.file = open(path, "r+b" if exists else "w+b")

        if exists:
            self.file.seek(0)
            raw = self.file.read(PAGE_SIZE)
            magic, version, page_count, freelist = _HEADER.unpack_from(raw)
            if magic != MAGIC:
                raise StorageError(f"{path!r} is not a LiteRel database")
            if version != VERSION:
                raise StorageError(f"unsupported file format version {version}")
            self.page_count, self.freelist = page_count, freelist
            self.is_new = False
        else:
            self.page_count, self.freelist = 1, 0
            self.dirty[0] = bytes(PAGE_SIZE)
            self.is_new = True
        self._saved_header = (self.page_count, self.freelist)
        self._disk_pages = self._file_pages()

    # ------------------------------------------------------------------ pages
    def get(self, pgno):
        self.stats["page_reads"] += 1
        if pgno in self.dirty:
            return self.dirty[pgno]
        if pgno in self.cache:
            self.cache.move_to_end(pgno)
            return self.cache[pgno]
        if not 0 <= pgno < self.page_count:
            raise StorageError(f"page {pgno} out of range")
        data = self._read_disk(pgno)
        self._cache_put(pgno, data)
        return data

    def put(self, pgno, data):
        if len(data) > PAGE_SIZE:
            raise StorageError(f"page {pgno} overflow ({len(data)} bytes)")
        if not 0 < pgno < self.page_count:
            raise StorageError(f"cannot write page {pgno}")
        self.dirty[pgno] = bytes(data).ljust(PAGE_SIZE, b"\x00")

    def allocate(self):
        """Return a zeroed page number, reusing the free list when possible."""
        if self.freelist:
            pgno = self.freelist
            (self.freelist,) = _U32.unpack_from(self.get(pgno))
        else:
            pgno = self.page_count
            self.page_count += 1
        self.dirty[pgno] = bytes(PAGE_SIZE)
        return pgno

    def free(self, pgno):
        self.put(pgno, _U32.pack(self.freelist))
        self.freelist = pgno

    # ----------------------------------------------------------- transactions
    def savepoint(self):
        return dict(self.dirty), self.page_count, self.freelist

    def restore(self, savepoint):
        dirty, self.page_count, self.freelist = savepoint
        self.dirty = dict(dirty)

    def rollback(self):
        self.dirty.clear()
        self.page_count, self.freelist = self._saved_header

    def commit(self):
        header_changed = (self.page_count, self.freelist) != self._saved_header
        if not self.dirty and not header_changed:
            return
        self.dirty[0] = _HEADER.pack(MAGIC, VERSION, self.page_count, self.freelist).ljust(
            PAGE_SIZE, b"\x00"
        )
        pages = sorted(self.dirty.items())

        if not self.in_memory:
            self._write_journal([p for p, _ in pages if p < self._disk_pages])

        for written, (pgno, data) in enumerate(pages):
            if self._fail_after_writes is not None and written >= self._fail_after_writes:
                self.file.flush()
                raise SimulatedCrash(f"simulated crash after {written} page writes")
            self.file.seek(pgno * PAGE_SIZE)
            self.file.write(data)
            self.stats["disk_writes"] += 1
        self._sync(self.file)

        if not self.in_memory:
            os.remove(self.journal_path)  # commit point

        for pgno, data in pages:
            self._cache_put(pgno, data)
        self.dirty.clear()
        self._saved_header = (self.page_count, self.freelist)
        self._disk_pages = self._file_pages()
        self.stats["commits"] += 1

    def close(self):
        self.dirty.clear()
        self.file.close()

    # ---------------------------------------------------------------- helpers
    def _write_journal(self, pgnos):
        body = bytearray(_JOURNAL_HEAD.pack(_JOURNAL_MAGIC, self._disk_pages, len(pgnos)))
        for pgno in pgnos:
            body += _U32.pack(pgno) + self._read_disk(pgno)
        body += _U32.pack(zlib.crc32(body))
        with open(self.journal_path, "wb") as journal:
            journal.write(body)
            self._sync(journal)

    def _recover(self):
        if not os.path.exists(self.journal_path):
            return
        with open(self.journal_path, "rb") as journal:
            body = journal.read()
        valid = (
            len(body) >= _JOURNAL_HEAD.size + 4
            and body[:4] == _JOURNAL_MAGIC
            and _U32.unpack_from(body, len(body) - 4)[0] == zlib.crc32(body[:-4])
        )
        if valid:
            _, orig_pages, count = _JOURNAL_HEAD.unpack_from(body)
            with open(self.path, "r+b") as db:
                offset = _JOURNAL_HEAD.size
                for _ in range(count):
                    (pgno,) = _U32.unpack_from(body, offset)
                    offset += 4
                    db.seek(pgno * PAGE_SIZE)
                    db.write(body[offset:offset + PAGE_SIZE])
                    offset += PAGE_SIZE
                db.truncate(orig_pages * PAGE_SIZE)
                self._sync(db)
        os.remove(self.journal_path)

    def _read_disk(self, pgno):
        self.stats["disk_reads"] += 1
        self.file.seek(pgno * PAGE_SIZE)
        return self.file.read(PAGE_SIZE).ljust(PAGE_SIZE, b"\x00")

    def _cache_put(self, pgno, data):
        self.cache[pgno] = data
        self.cache.move_to_end(pgno)
        while len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)

    def _file_pages(self):
        self.file.seek(0, io.SEEK_END)
        return self.file.tell() // PAGE_SIZE

    def _sync(self, handle):
        handle.flush()
        if not self.in_memory:
            os.fsync(handle.fileno())

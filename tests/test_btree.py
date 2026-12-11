import random

import pytest

from literel.btree import MAX_PAYLOAD, BTree
from literel.errors import ConstraintError
from literel.pager import Pager


@pytest.fixture
def tree():
    pager = Pager(":memory:")
    pager.allocate()  # page 1, mimic the catalog
    return BTree.create(pager)


def test_insert_search_and_ordered_scan(tree):
    keys = list(range(5000))
    random.Random(1).shuffle(keys)
    for k in keys:
        tree.insert(k, f"value-{k}".encode())
    assert tree.depth() >= 2
    assert tree.search(4321) == b"value-4321"
    assert tree.search(99999) is None
    assert [k for k, _ in tree.scan()] == sorted(keys)


def test_range_bounds(tree):
    for k in range(0, 1000, 2):
        tree.insert(k, b"x")
    assert [k for k, _ in tree.scan(10, 20)] == [10, 12, 14, 16, 18, 20]
    assert [k for k, _ in tree.scan(10, 20, lo_incl=False, hi_incl=False)] == [12, 14, 16, 18]
    assert [k for k, _ in tree.scan(11, 15)] == [12, 14]
    assert [k for k, _ in tree.scan(None, 4)] == [0, 2, 4]
    assert [k for k, _ in tree.scan(994, None)] == [994, 996, 998]
    assert list(tree.scan(50, 40)) == []


def test_duplicates_and_replace(tree):
    tree.insert(1, b"a")
    with pytest.raises(ConstraintError):
        tree.insert(1, b"b")
    tree.insert(1, b"b", replace=True)
    assert tree.search(1) == b"b"


def test_variable_size_payloads_split_safely(tree):
    rng = random.Random(7)
    expected = {}
    for k in rng.sample(range(100000), 3000):
        value = bytes([k % 256]) * rng.randint(1, MAX_PAYLOAD)
        tree.insert(k, value)
        expected[k] = value
    assert dict(tree.scan()) == expected


def test_payload_limit(tree):
    with pytest.raises(ConstraintError):
        tree.insert(1, b"x" * (MAX_PAYLOAD + 1))


def test_random_operations_match_dict(tree):
    rng = random.Random(42)
    model = {}
    for _ in range(20000):
        k = rng.randint(-500, 3000)
        op = rng.random()
        if op < 0.6:
            v = rng.randbytes(rng.randint(0, 60))
            tree.insert(k, v, replace=True)
            model[k] = v
        elif op < 0.9:
            assert tree.delete(k) == (k in model)
            model.pop(k, None)
        else:
            assert tree.search(k) == model.get(k)
    assert list(tree.scan()) == sorted(model.items())
    assert tree.max_key() == max(model)


def test_destroy_returns_pages_to_freelist():
    pager = Pager(":memory:")
    pager.allocate()
    tree = BTree.create(pager)
    for k in range(3000):
        tree.insert(k, b"y" * 100)
    pages_before = pager.page_count
    tree.destroy()
    again = BTree.create(pager)
    for k in range(3000):
        again.insert(k, b"y" * 100)
    assert pager.page_count == pages_before  # every page was reused

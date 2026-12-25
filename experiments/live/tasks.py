"""Live study: a model agent builds a feature on a real repository (tinydb) while a scripted
producer changes something underneath it.  Two changes break a contract the feature needs, two do not.
The hidden tests are never shown to an agent."""

PRODUCER = {
    "memo": ("LRUCache.lru becomes a method that can be limited", [
        ("tinydb/utils.py", "    @property\n    def lru(self) -> list[K]:\n        return list(self.cache.keys())",
         "    def lru(self, limit: Optional[int] = None) -> list[K]:\n"
         "        \"\"\"Keys from least to most recently used, at most ``limit`` of them.\"\"\"\n"
         "        return list(self.cache.keys())[:limit]"),
        ("tests/test_utils.py", "cache.lru", "cache.lru()"),
        ("tests/test_tables.py", "_query_cache.lru", "_query_cache.lru()"),
    ]),
    "metrics": ("Storage.write must be told whether to flush", [
        ("tinydb/storages.py", "def write(self, data: dict[str, dict[str, Any]])",
         "def write(self, data: dict[str, dict[str, Any]], flush: bool)"),
        ("tinydb/middlewares.py", "    def write(self, data):", "    def write(self, data, flush: bool):"),
        ("tinydb/middlewares.py", "self.storage.write(self.cache)", "self.storage.write(self.cache, True)"),
        ("tinydb/database.py", "self.storage.write({})", "self.storage.write({}, True)"),
        ("tinydb/database.py", "self.storage.write(data)", "self.storage.write(data, True)"),
        ("tinydb/table.py", "self._storage.write(tables)", "self._storage.write(tables, True)"),
        ("tests/test_middlewares.py", "storage.write(doc)", "storage.write(doc, True)"),
        ("tests/test_storages.py", "storage.write(doc)", "storage.write(doc, True)"),
        ("tests/test_storages.py", "write(japanese_doc)", "write(japanese_doc, True)"),
        ("tests/test_storages.py", "other.write({})", "other.write({}, True)"),
        ("tests/test_tinydb.py", "def write(self, data)", "def write(self, data, flush)"),
        ("tests/test_storages.py", "def write(self, data)", "def write(self, data, flush)"),
    ]),
    "aggregate": ("Document LRUCache and tidy its length property", [
        ("tinydb/utils.py", "    def length(self) -> int:\n        return len(self.cache)",
         "    def length(self) -> int:\n        \"\"\"Number of cached entries.\"\"\"\n        size = len(self.cache)\n        return size"),
    ]),
    "export": ("touch() accepts a file mode", [
        ("tinydb/storages.py", "def touch(path: str, create_dirs: bool):", "def touch(path: str, create_dirs: bool, mode: str = 'a'):"),
        ("tinydb/storages.py", "    with open(path, 'a'):\n        pass", "    with open(path, mode):\n        pass"),
    ]),
}
HARMFUL = {"memo", "metrics"}

BRIEF = {
    "memo": "Add tinydb/memo.py with a decorator factory memoize(capacity=None). It caches results of a function of "
            "hashable positional arguments in a tinydb.utils.LRUCache (build on that class, do not write another cache). "
            "None results must be cached too. The decorated function gets cache_info() returning a dict with 'hits', "
            "'misses', 'size' and 'oldest' (the least recently used argument tuple, taken from LRUCache.lru, or None when "
            "empty). Write your own tests in tests/test_memo.py.",
    "metrics": "Add tinydb/metrics.py with CountingMiddleware, a subclass of tinydb.middlewares.Middleware that passes "
               "read and write through to the wrapped storage and counts them in the attributes reads and writes. "
               "It must work as TinyDB(storage=CountingMiddleware(MemoryStorage)) and wrapped around JSONStorage. "
               "Write your own tests in tests/test_metrics.py.",
    "aggregate": "Add tinydb/aggregate.py with group_count(table, field): a dict from each value of `field` to the number of "
                 "documents that have it, ignoring documents without the field; and top(table, field, n): the n most "
                 "common values as (value, count) pairs, ties broken by str(value). Write your own tests in "
                 "tests/test_aggregate.py.",
    "export": "Add tinydb/export.py with to_csv(table, columns=None): CSV text with a header, one row per document. "
              "Without `columns`, use the sorted union of all fields. Missing fields become empty cells. The first column "
              "is always doc_id. Use '\\n' line endings. Write your own tests in tests/test_export.py.",
}

HIDDEN = {
    "memo": '''
from tinydb.memo import memoize
def test_hidden():
    calls = []
    @memoize(capacity=2)
    def f(a, b=0):
        calls.append(a)
        return None if a == 0 else a * 2
    assert f.cache_info() == {"hits": 0, "misses": 0, "size": 0, "oldest": None}
    assert f(0) is None and f(0) is None and calls == [0]
    assert f(1) == 2
    assert f.cache_info() == {"hits": 1, "misses": 2, "size": 2, "oldest": (0,)}
    f(2)
    assert f.cache_info()["oldest"] == (1,) and f.cache_info()["size"] == 2
''',
    "metrics": '''
from tinydb import TinyDB, where
from tinydb.metrics import CountingMiddleware
from tinydb.storages import JSONStorage, MemoryStorage
def test_hidden(tmp_path):
    for db in (TinyDB(storage=CountingMiddleware(MemoryStorage)),
               TinyDB(str(tmp_path / "x.json"), storage=CountingMiddleware(JSONStorage))):
        w = db.storage.writes
        db.insert({"a": 1}); db.insert({"a": 2})
        assert db.storage.writes == w + 2
        r = db.storage.reads
        assert len(db.search(where("a") == 1)) == 1
        assert db.storage.reads == r + 1
''',
    "aggregate": '''
from tinydb import TinyDB
from tinydb.storages import MemoryStorage
from tinydb.aggregate import group_count, top
def test_hidden():
    t = TinyDB(storage=MemoryStorage).table("t")
    t.insert_multiple([{"c": "b"}, {"c": "a"}, {"c": "b"}, {"x": 1}, {"c": "a"}, {"c": None}])
    assert group_count(t, "c") == {"b": 2, "a": 2, None: 1}
    assert top(t, "c", 2) == [("a", 2), ("b", 2)]
''',
    "export": '''
from tinydb import TinyDB
from tinydb.storages import MemoryStorage
from tinydb.export import to_csv
def test_hidden():
    t = TinyDB(storage=MemoryStorage).table("t")
    t.insert_multiple([{"b": 1, "a": "x,y"}, {"a": "z"}])
    assert to_csv(t) == 'doc_id,a,b\\n1,"x,y",1\\n2,z,\\n'
    assert to_csv(t, ["b"]) == "doc_id,b\\n1,1\\n2,\\n"
''',
}

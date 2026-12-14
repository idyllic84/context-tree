"""Embedding vectors for recall by meaning: unit vectors as float32 arrays in memory (a bounded cache), float32 blobs on disk.

The disk table is the one the pilot's VectorCache writes (h = sha1 of the text, n = dimensions, data = packed float32), so an
existing cache is reused. embed(texts) returns a matrix of unit vectors, one row per text, computing only the missing ones.
"""
import hashlib
import sqlite3
import threading
from collections import OrderedDict

import numpy as np

KEEP = 40000          # unit vectors kept in memory (1536 dimensions: 6 KB each)


class Vectors:
    def __init__(self, path, compute=None, keep=KEEP):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute('create table if not exists v (h text primary key, n integer, data blob)')
        self.lock = threading.Lock()
        self.compute, self.keep = compute, keep
        self.unit = OrderedDict()

    @staticmethod
    def _h(t):
        return hashlib.sha1(t.encode('utf-8')).hexdigest()

    @staticmethod
    def _norm(v):
        v = np.asarray(v, dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    def _put(self, t, v):
        self.unit[t] = v
        self.unit.move_to_end(t)
        while len(self.unit) > self.keep: self.unit.popitem(last=False)

    def embed(self, texts):
        texts = [t or ' ' for t in texts]
        with self.lock:
            need = [t for t in dict.fromkeys(texts) if t not in self.unit]
            if need:
                hs = {self._h(t): t for t in need}
                keys = list(hs)
                for k in range(0, len(keys), 900):
                    part = keys[k:k + 900]
                    for h, n, data in self.db.execute(f"select h, n, data from v where h in ({','.join('?' * len(part))})", part).fetchall():
                        self._put(hs[h], self._norm(np.frombuffer(data, dtype=np.float32, count=n)))
                need = [t for t in need if t not in self.unit]
        if need:
            if self.compute is None:
                from context_tree.common import llm as base
                self.compute = base.embeddings
            for i in range(0, len(need), 96):
                part = need[i:i + 96]
                vecs = self.compute(part)
                with self.lock:
                    for t, v in zip(part, vecs):
                        a = np.asarray(v, dtype=np.float32)
                        self.db.execute('insert or replace into v values(?,?,?)', (self._h(t), len(a), a.tobytes()))
                        self._put(t, self._norm(a))
                    self.db.commit()
        with self.lock:
            rows = []
            for t in texts:
                v = self.unit.get(t)
                if v is None:                           # evicted meanwhile (a very large call): read it again
                    r = self.db.execute('select n, data from v where h=?', (self._h(t),)).fetchone()
                    v = self._norm(np.frombuffer(r[1], dtype=np.float32, count=r[0]))
                rows.append(v)
            return np.stack(rows) if rows else np.zeros((0, 1), dtype=np.float32)

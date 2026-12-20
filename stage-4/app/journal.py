"""Durable journal on SQLite (WAL, synchronous=FULL) with group commit.

Operations are queued in the order the state applied them; a committer thread writes each
batch in one transaction and then marks it durable.  A response is sent only after the
journal sequence it depends on is durable.
"""
import json
import os
import sqlite3
import sys
import threading


class Journal:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("CREATE TABLE IF NOT EXISTS j (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
                          " data TEXT NOT NULL)")
        self.cv = threading.Condition()
        self.queue = []
        self.submitted = 0
        self.durable = 0
        self.thread = None

    def load(self):
        """-> (reset doc or None, [entries], as_of floor, imported day)"""
        reset, entries, floor, imp = None, [], 0, 0
        for kind, data in self.conn.execute("SELECT kind, data FROM j ORDER BY id"):
            if kind == "reset":
                reset, entries, floor, imp = json.loads(data), [], 0, 0
            elif kind == "floor":
                floor = int(data)
            elif kind == "imp":
                imp = int(data)
            else:
                entries.append(json.loads(data))
        return reset, entries, floor, imp

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="journal")
        self.thread.start()

    def submit(self, op):
        """op: ("append", entry) or ("replace", reset_doc, [entries], floor, imp). Returns a sequence."""
        with self.cv:
            self.submitted += 1
            self.queue.append((self.submitted, op))
            self.cv.notify_all()
            return self.submitted

    def last(self):
        with self.cv:
            return self.submitted

    def sync(self):
        """Wait until everything submitted so far is durable."""
        seq = self.submitted
        if self.durable < seq:
            self.wait(seq)

    def wait(self, seq):
        with self.cv:
            while self.durable < seq:
                self.cv.wait()

    def _run(self):
        try:
            while True:
                with self.cv:
                    while not self.queue:
                        self.cv.wait()
                    batch, self.queue = self.queue, []
                c = self.conn
                c.execute("BEGIN IMMEDIATE")
                for _, op in batch:
                    if op[0] == "append":
                        c.execute("INSERT INTO j(kind, data) VALUES ('entry', ?)",
                                  (json.dumps(op[1], separators=(",", ":")),))
                    else:
                        c.execute("DELETE FROM j")
                        c.execute("INSERT INTO j(kind, data) VALUES ('reset', ?)",
                                  (json.dumps(op[1], separators=(",", ":")),))
                        c.execute("INSERT INTO j(kind, data) VALUES ('floor', ?)",
                                  (str(op[3]),))
                        c.execute("INSERT INTO j(kind, data) VALUES ('imp', ?)", (str(op[4]),))
                        c.executemany("INSERT INTO j(kind, data) VALUES ('entry', ?)",
                                      [(json.dumps(e, separators=(",", ":")),) for e in op[2]])
                c.execute("COMMIT")
                with self.cv:
                    self.durable = batch[-1][0]
                    self.cv.notify_all()
        except BaseException as exc:  # never answer from a state that is not on disk
            print("journal failure: %r" % (exc,), file=sys.stderr, flush=True)
            os._exit(70)

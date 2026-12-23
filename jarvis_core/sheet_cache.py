"""
The rows of a Google Sheet tab, kept in memory so a request doesn't have to
wait for Google. A change made through Jarvis re-reads the tab straight away;
a row typed into the sheet itself shows up within the hour.
"""
import threading
import time

MAX_AGE_SECONDS = 60 * 60
RETRY_SECONDS = 60


class SheetCache:
    def __init__(self, name, read):
        """name: for the log. read: a function that returns the rows."""
        self.name, self._read = name, read
        self._lock = threading.Lock()
        self._rows, self._good_until = None, 0
        self._begun = self._kept = 0

    def get(self):
        """The rows, at most an hour old. If Google can't be reached then, the
        copy there is: a slightly old list is more use than none."""
        rows = self._rows
        if rows is None:
            return self.load()
        if time.monotonic() >= self._good_until:
            # Anyone else who asks meanwhile gets the copy, without a wait
            self._good_until = time.monotonic() + RETRY_SECONDS
            try:
                return self.load()
            except Exception as e:
                print(f"[Cache] {self.name}: couldn't re-read it, using the older copy: {e}", flush=True)
        return rows

    def load(self):
        """Read the rows now."""
        with self._lock:
            self._begun += 1
            turn = self._begun
        rows = self._read()
        with self._lock:
            # Two people at once: the read that began last has both changes
            if turn > self._kept:
                self._kept, self._rows, self._good_until = turn, rows, time.monotonic() + MAX_AGE_SECONDS
        print(f"[Cache] {self.name}: {len(rows)} rows", flush=True)
        return rows

    def refresh(self):
        """Start afresh, as before the morning brief: if Google can't be
        reached now, say so rather than pass off yesterday's list as today's."""
        self._rows = None
        return self.load()

"""Bounded, local-only projection of a trusted producer's explicit task events."""

import json
import math
import re
import time
from collections import deque
from itertools import islice

from task_protocol import clean_label

PREFIX = b"RU_EVENT "
READ_LIMIT = 64 * 1024
LINE_LIMIT = 4096
METRIC_LIMIT = 20
METRIC = re.compile(r"[A-Za-z][A-Za-z0-9_. /-]{0,47}\Z")


def number(value):
    return type(value) in (int, float) and -1e30 <= value <= 1e30


class Events:
    def __init__(self, path, prefixed):
        self.path, self.prefixed = path, prefixed
        self.position = 0
        self.partial = b""
        self.skip_line = False
        self.phase = self.progress = self._pace = None
        self.metrics = {}
        self.alerts = deque(maxlen=8)
        self.history = deque(maxlen=16)
        self.dropped = self.invalid = 0
        self.last_event = None

    def feed(self, line, *, at, stamp):
        if self.prefixed:
            if not line.startswith(PREFIX):
                return
            line = line[len(PREFIX):]
        if len(line) > LINE_LIMIT:
            self.invalid += 1
            return
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            self.invalid += 1
            return
        if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
            self.invalid += 1
            return
        self.last_event = at
        phase = clean_label(value.get("phase"), 48)
        if phase and phase != self.phase:
            self.phase, self.progress, self._pace = phase, None, None
            self.history.append({"at": at, "phase": phase})
        p = value.get("progress")
        if isinstance(p, dict):
            done, total = p.get("done"), p.get("total")
            unit = clean_label(p.get("unit"), 24)
            if unit and number(done) and done >= 0 and (total is None or number(total) and 0 < total and done <= total):
                prior = self.progress
                if prior is None or prior["unit"] != unit or prior["total"] != total or done < prior["done"]:
                    self._pace = (done, stamp)
                self.progress = {"done": done, "total": total, "unit": unit, "eta_s": None}
                baseline, start = self._pace
                if total is not None and done > baseline and stamp > start:
                    eta = (total - done) * (stamp - start) / (done - baseline)
                    if math.isfinite(eta) and eta <= 10**9:
                        self.progress["eta_s"] = round(eta, 2)
        metrics = value.get("metrics")
        if isinstance(metrics, dict):
            for key, item in islice(metrics.items(), METRIC_LIMIT):
                if not METRIC.fullmatch(key) or (key not in self.metrics and len(self.metrics) >= METRIC_LIMIT):
                    continue
                val, unit = (item.get("value"), clean_label(item.get("unit"), 24)) if isinstance(item, dict) else (item, "")
                if number(val):
                    prior = self.metrics.get(key)
                    if prior is None or prior["unit"] != unit:
                        prior = self.metrics[key] = {"unit": unit, "trend": deque(maxlen=16)}
                    prior["trend"].append(val)
        if value.get("level") in ("warning", "error"):
            # Codes are safe to project; arbitrary process text stays in the local logs.
            code = value.get("code")
            self.alerts.append({"at": at, "level": value["level"],
                                "code": code if isinstance(code, str) and METRIC.fullmatch(code) else "see log"})

    def read(self, *, final=False):
        if self.path is None:
            return
        try:
            if self.path.is_symlink() or self.path.is_junction() or not self.path.is_file():
                return
            with self.path.open("rb") as stream:
                size = stream.seek(0, 2)
                if size < self.position:
                    self.position, self.partial, self.skip_line, self._pace, self.progress = 0, b"", False, None, None
                    self.dropped += 1
                if size - self.position > READ_LIMIT:
                    self.position, self.partial, self.skip_line = size - READ_LIMIT, b"", True
                    self.dropped += 1
                stream.seek(self.position)
                chunk = stream.read(min(READ_LIMIT, size - self.position))
                self.position += len(chunk)
        except OSError:
            return
        if not chunk and not final:
            return
        lines = (self.partial + chunk).split(b"\n")
        self.partial = b"" if final else lines.pop()
        stamp, at = time.monotonic(), time.time()
        for line in lines:
            if self.skip_line:
                self.skip_line = False
            elif line:
                self.feed(line, at=at, stamp=stamp)
        if len(self.partial) > LINE_LIMIT + len(PREFIX):
            self.partial, self.skip_line = b"", True
            self.invalid += 1

    def snapshot(self, *, final=False):
        progress = dict(self.progress) if self.progress else None
        if progress and (final or self.last_event is None or time.time() - self.last_event >= 15):
            progress["eta_s"] = None
        return {"source": "stdout" if self.prefixed else "events", "phase": self.phase, "progress": progress,
                "metrics": {k: {"value": m["trend"][-1], "unit": m["unit"], "trend": list(m["trend"])}
                            for k, m in self.metrics.items()}, "alerts": list(self.alerts), "phases": list(self.history),
                "last_event": self.last_event, "skipped_windows": self.dropped, "invalid": self.invalid}

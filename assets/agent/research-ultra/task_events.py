"""Bounded, local-only projection of a trusted producer's explicit task events."""

import json
import math
import time
from collections import deque
from itertools import islice

from task_protocol import clean_label
from training_telemetry import LINE_LIMIT, METRIC, METRIC_LIMIT, number, training_metrics, training_progress

PREFIX = b"RU_EVENT "
READ_LIMIT = 64 * 1024
STEP_FRESH_S = 15


class Events:
    def __init__(self, path, prefixed, *, training=False):
        self.path, self.prefixed = path, prefixed
        self.training = training
        self.position = 0
        self.partial = b""
        self.skip_line = False
        self.phase = self.progress = self._pace = self._step_stamp = None
        self.metrics = {}
        self.alerts = deque(maxlen=8)
        self.history = deque(maxlen=16)
        self.dropped = self.invalid = 0
        self.last_event = self.last_step = None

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
        p, metrics, split = value.get("progress"), value.get("metrics"), None
        if self.training:
            rank, split = value.get("rank"), value.get("split")
            if (type(rank) is not int or rank != 0 or
                ("progress" in value and (not training_progress(p) or
                 self.progress is not None and p["done"] < self.progress["done"])) or
                ("metrics" in value and (p is None or not training_metrics(split, metrics)))):
                self.invalid += 1
                return
        self.last_event = at
        phase = clean_label(value.get("phase"), 48)
        if phase and phase != self.phase:
            self.phase = phase
            if not self.training:
                self.progress = self._pace = self._step_stamp = self.last_step = None
            self.history.append({"at": at, "phase": phase})
        if isinstance(p, dict):
            done, total = p.get("done"), p.get("total")
            unit = clean_label(p.get("unit"), 24)
            if unit and number(done) and done >= 0 and (total is None or number(total) and 0 < total and done <= total):
                self._advance(done, total, unit, at, stamp)
        if isinstance(metrics, dict):
            for key, item in islice(metrics.items(), METRIC_LIMIT):
                if not METRIC.fullmatch(key):
                    continue
                val = item.get("value") if isinstance(item, dict) else item
                if not number(val):
                    continue
                if self.training:
                    unit = item["unit"]
                else:
                    unit = clean_label(item.get("unit"), 24) if isinstance(item, dict) else ""
                name = f"{split}/{key}" if self.training else key
                prior = self.metrics.get(name)
                if prior is not None and prior["unit"] != unit:
                    # The base metric key cannot contain a bracket.
                    name = f"{name} [{unit}]"
                    prior = self.metrics.get(name)
                if prior is None:
                    if len(self.metrics) >= METRIC_LIMIT:
                        continue
                    fields = {"name": key, "split": split} if self.training else {"name": key} if name != key else {}
                    prior = self.metrics[name] = {"unit": unit, "trend": deque(maxlen=16), **fields}
                prior["trend"].append(val)
        if value.get("level") in ("warning", "error"):
            # Codes are safe to project; arbitrary process text stays in the local logs.
            code = value.get("code")
            self.alerts.append({"at": at, "level": value["level"],
                                "code": code if isinstance(code, str) and METRIC.fullmatch(code) else "see log"})

    def _advance(self, done, total, unit, at, stamp):
        prior = self.progress
        reset = prior is None or prior["unit"] != unit or prior["total"] != total or done < prior["done"]
        if not reset and done == prior["done"]:
            return
        if reset:
            self._pace = (done, stamp)
        elif stamp != self._step_stamp:
            self._pace = (prior["done"], self._step_stamp)
        # Multiple advances read in one poll share a timestamp and use the previous distinct sample.
        self._step_stamp, self.last_step = stamp, at
        baseline, start = self._pace
        eta = None
        if total is not None and done > baseline and 0 < stamp - start < STEP_FRESH_S:
            remaining = (total - done) * (stamp - start) / (done - baseline)
            if math.isfinite(remaining) and remaining <= 10**9:
                eta = round(remaining, 2)
        self.progress = {"done": done, "total": total, "unit": unit, "eta_s": eta}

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
                    self._step_stamp = self.last_step = None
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
        if progress and (final or time.monotonic() - self._step_stamp >= STEP_FRESH_S):
            progress["eta_s"] = None
        return {"source": "training" if self.training else "stdout" if self.prefixed else "events",
                "phase": self.phase, "progress": progress,
                "metrics": {k: {**m, "value": m["trend"][-1], "trend": list(m["trend"])} for k, m in self.metrics.items()},
                "alerts": list(self.alerts), "phases": list(self.history), "last_event": self.last_event,
                "last_step": self.last_step, "skipped_windows": self.dropped, "invalid": self.invalid}

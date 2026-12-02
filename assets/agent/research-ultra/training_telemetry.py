"""Rank-zero optimizer telemetry for approved normal training entrypoints.

A registered training producer appends v1 JSONL to RU_TASK_EVENTS. Frames have
rank=0 and can carry progress in optimizer steps. A metric frame declares one
split, a progress counter, and per-metric value and unit pairs.
"""

import json
import os
import re
import time

LINE_LIMIT = 4096
METRIC_LIMIT = 20
METRIC = re.compile(r"[A-Za-z][A-Za-z0-9_. /-]{0,47}\Z")
SPLIT = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,23}\Z")
UNIT = re.compile(r"[A-Za-z0-9%][A-Za-z0-9_% ./^*()-]{0,23}\Z")
STEP_UNIT = "optimizer steps"
MAX_STEPS = 2**53 - 1


def number(value):
    return type(value) in (int, float) and -1e30 <= value <= 1e30


def label(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def training_progress(progress):
    if not isinstance(progress, dict) or progress.get("unit") != STEP_UNIT:
        return False
    done, total = progress.get("done"), progress.get("total")
    return (type(done) is int and 0 <= done <= MAX_STEPS and
            (total is None or type(total) is int and 0 < total <= MAX_STEPS and done <= total))


def training_metrics(split, metrics):
    return (label(split, SPLIT) and isinstance(metrics, dict) and 0 < len(metrics) <= METRIC_LIMIT and
            all(label(name, METRIC) and isinstance(item, dict) and number(item.get("value")) and
                label(item.get("unit"), UNIT) for name, item in metrics.items()))


class TrainingRecorder:
    def __init__(self, *, rank):
        if type(rank) is not int or rank < 0:
            raise ValueError("training telemetry requires an explicit global rank")
        self.path = os.environ.get("RU_TASK_EVENTS") if rank == 0 else None

    def record(self, step, *, total=None, phase=None, split=None, metrics=None):
        """Record a completed optimizer-step count and optional {name: (value, unit)} metrics."""
        if not self.path:
            return
        progress = {"done": step, "total": total, "unit": STEP_UNIT}
        if not training_progress(progress):
            raise ValueError("invalid optimizer-step progress")
        event = {"v": 1, "rank": 0, "progress": progress}
        if phase is not None:
            event["phase"] = phase
        if metrics is not None:
            values = {name: {"value": value, "unit": unit} for name, (value, unit) in metrics.items()}
            if not training_metrics(split, values):
                raise ValueError("training metrics require an explicit split, finite values, and units")
            event.update(split=split, metrics=values)
        line = json.dumps(event, allow_nan=False, separators=(",", ":")).encode("ascii")
        if len(line) > LINE_LIMIT:
            raise ValueError("training event exceeds the JSONL record limit")
        with open(self.path, "ab") as stream:
            stream.write(line + b"\n")


def transformers_callback(*, metrics):
    """Build a Trainer callback with an explicit {log_key: (split, name, unit)} mapping."""
    from transformers import TrainerCallback

    configured = tuple((key, split, name, unit) for key, (split, name, unit) in metrics.items())
    if not all(label(split, SPLIT) and label(name, METRIC) and label(unit, UNIT)
               for _, split, name, unit in configured):
        raise ValueError("training metric mappings require a split, metric name, and unit")

    class RecorderCallback(TrainerCallback):
        def on_train_begin(self, args, state, control, **kwargs):
            self.recorder = TrainingRecorder(rank=0 if state.is_world_process_zero else 1)
            self.sampled = time.monotonic()
            self.observe(state, phase="training")

        def observe(self, state, **fields):
            self.recorder.record(state.global_step, total=state.max_steps or None, **fields)

        def on_step_end(self, args, state, control, **kwargs):
            if not self.recorder.path:
                return
            now = time.monotonic()
            if now - self.sampled >= 1:
                self.observe(state)
                self.sampled = now

        def on_log(self, args, state, control, logs=None, **kwargs):
            if not getattr(self, "recorder", None) or not self.recorder.path or not logs:
                return
            by_split = {}
            for key, split, name, unit in configured:
                if number(value := logs.get(key)):
                    observed = by_split.setdefault(split, {})
                    if (name in observed and observed[name][1] != unit) or len(observed) >= METRIC_LIMIT:
                        self.observe(state, split=split, metrics=observed)
                        observed.clear()
                    observed[name] = (value, unit)
            for split, observed in by_split.items():
                self.observe(state, split=split, metrics=observed)

        def on_train_end(self, args, state, control, **kwargs):
            self.observe(state)

    return RecorderCallback()

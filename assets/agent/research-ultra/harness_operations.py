"""A project-local Harness² loop for independently verifiable review-gate diagnosis."""

import hashlib
import json
import math
import os
import sqlite3
from contextlib import contextmanager

from run import RUN_ID
from task_protocol import DIGEST, bindings, fingerprint, gate_reason, json_text

KEY = "harness_operational_v1"
SCHEMA = 1
HISTORY_LIMIT = 64
MAX_STATE = 524288
ACTION_LIMIT = 8
REVIEW_KINDS = ("acceptance", "decision", "evidence")
MISSING = " not signed or revoked"
ERRORS = (sqlite3.Error, OSError, ValueError, KeyError, TypeError, IndexError, RecursionError, OverflowError)


def scope(project):
    path = project.as_posix()
    return hashlib.sha256((path.lower() if os.name == "nt" else path).encode("utf-8")).hexdigest()


def valid_id(value):
    return isinstance(value, str) and RUN_ID.fullmatch(value) and value == value.lower()


def valid_edge(value):
    return isinstance(value, list) and len(value) == 2 and valid_id(value[0]) and value[1] in REVIEW_KINDS


def encoded_state(store):
    saved = store.db.execute("SELECT CASE WHEN length(data)<=? THEN data END FROM settings WHERE key=?",
                             (MAX_STATE, KEY)).fetchone()
    if saved is not None and saved[0] is None:
        raise ValueError("oversized operating evidence")
    return None if saved is None else saved[0]


def load(store, encoded):
    project = scope(store.project)
    if encoded is None:
        return {"schema": SCHEMA, "scope": project, "trials": [], "discarded": 0}
    state = json.loads(encoded)
    if (state["schema"] != SCHEMA or state["scope"] != project or not isinstance(state["trials"], list)
            or len(state["trials"]) > HISTORY_LIMIT or type(state["discarded"]) is not int or state["discarded"] < 0):
        raise ValueError("invalid or foreign operational evidence")
    previous = 0
    reference = store.db.cursor()
    for trial in state["trials"]:
        wave, block, at = trial["wave"], trial["block"], trial["at"]
        gaps, count, outcome = trial["candidate"], trial["oracle_count"], trial["outcome"]
        if (type(wave) is not int or type(block) is not int or not 0 < block < wave or wave <= previous
                or not math.isfinite(at) or at <= 0 or not valid_id(trial["target"])
                or not DIGEST.fullmatch(trial["key"]) or not DIGEST.fullmatch(trial["signature"])
                or not valid_edge(trial["baseline"]) or not isinstance(gaps, list) or not all(map(valid_edge, gaps))
                or len(gaps) > 64 or type(count) is not int or not 0 <= count <= 64
                or outcome not in ("retained", "reused", "no_gain", "rejected")):
            raise ValueError("invalid operational trial")
        if outcome != "rejected" and (trial["baseline"] not in gaps or len(gaps) != count or len(set(map(tuple, gaps))) != count
                                      or (count > 1) != (outcome in ("retained", "reused"))):
            raise ValueError("inconsistent operational result")
        if outcome == "reused" and (not valid_id(trial["from_task"]) or trial["from_task"] == trial["target"]
                                    or type(trial["from_wave"]) is not int or not 0 < trial["from_wave"] < wave):
            raise ValueError("invalid reuse source")
        linked = reference.execute("""SELECT 1 FROM events w, events b
            WHERE w.seq=? AND w.name='supervisor_stopped' AND w.at=?
            AND b.seq=? AND b.task=? AND b.name='blocked' AND json_extract(b.data,'$.reason')=?""",
            (wave, at, block, trial["target"], f"{trial['baseline'][1]}: {trial['baseline'][0]}{MISSING}")).fetchone()
        if not linked:
            raise ValueError("unlinked operational trial")
        previous = wave
    return state


def review_edges(row):
    return [(dep["task"], dep["require"]) for dep in row["spec"]["deps"] if dep["require"] in REVIEW_KINDS]


def reason_key(reason, edges):
    return next(((task, kind) for task, kind in edges if reason == f"{kind}: {task}{MISSING}"), None)


def eligible(row):
    return row["state"] == "queued" and row["approved"] and row["spec"]["argv"] is not None


def trial_key(row, edges):
    return fingerprint([SCHEMA, row["spec"]["kind"], sorted(kind for _, kind in edges)])


def proposed_gaps(edges, rows, gates):
    # Project missing direct review marks, not what is scientifically ready to sign.
    candidate = []
    for name, kind in edges:
        parent = rows[name]
        if parent["state"] != "succeeded":
            continue
        mark = gates.get((name, kind))
        if mark is None or mark.get("completion") != fingerprint(parent["result"] or {}):
            candidate.append((name, kind))
    return sorted(candidate)


def prior_lesson(trials, key, row):
    for trial in reversed(trials):
        if trial["key"] != key:
            continue
        if trial["outcome"] == "rejected":
            return None
        if trial["outcome"] == "retained" and trial["target"] != row["id"] and trial["at"] < row["created"]:
            return trial
    return None


def check(store, row, edges, rows, gates, recorded=None):
    reason = bindings(store, row, rows, gates)[1]
    first = reason_key(reason, edges)
    if first is None or (recorded is not None and recorded != reason):
        return None
    candidate = proposed_gaps(edges, rows, gates)
    # Independent of the candidate traversal; use the scheduler's existing gate oracle.
    expected = sorted((name, kind) for name, kind in edges if gate_reason(
        store.project, rows[name], {"task": name, "require": kind}, gates) == f"{kind}: {name}{MISSING}")
    outcome = "rejected" if candidate != expected or first not in expected else "retained" if len(expected) > 1 else "no_gain"
    return first, candidate, expected, outcome


@contextmanager
def read_snapshot(store):
    store.db.execute("BEGIN")
    try:
        yield
    finally:
        store.db.rollback()


def settle_wave(store, snapshot, selected, start, stop):
    """Try one check after workstation authority and device leases have been released."""
    waiting = {row["id"] for row in snapshot["tasks"] if row["state"] == "queued" and row["approved"]
               and (selected is None or row["id"] in selected) and (row["reason"] or "").endswith(MISSING)
               and sum(dep["require"] in REVIEW_KINDS for dep in row["deps"]) >= 2}
    if not waiting:
        return
    try:
        timeout = store.db.execute("PRAGMA busy_timeout").fetchone()[0]
        store.db.execute("PRAGMA busy_timeout=0")
        try:
            with read_snapshot(store):
                update = probe_wave(store, waiting, start, stop)
            if update is None:
                return
            before, after = update
            # Do not publish a comparison against a past gate state. Keep the write lock short.
            with store.tx():
                if store.db.execute("SELECT max(seq) FROM events").fetchone()[0] != stop:
                    return
                if before is None:
                    store.db.execute("INSERT OR IGNORE INTO settings(key,data) VALUES(?,?)", (KEY, after))
                else:
                    store.db.execute("UPDATE settings SET data=? WHERE key=? AND data=?", (after, KEY, before))
        finally:
            store.db.execute(f"PRAGMA busy_timeout={timeout}")
    except ERRORS:
        # The observer cannot change a settled wave's exit status or wake payload.
        return


def probe_wave(store, waiting, start, stop):
    tip = store.db.execute("SELECT seq,at FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    if tip is None or tip["seq"] != stop:
        return None
    before = encoded_state(store)
    state = load(store, before)
    trials = state["trials"]
    if trials and trials[-1]["wave"] >= stop:
        return None
    events = store.db.execute("""SELECT seq,task,data FROM events
        WHERE seq>? AND seq<? AND name='blocked' AND length(data)<=1024 ORDER BY seq DESC LIMIT 512""", (start, stop))
    rows = gates = None
    for event in events:
        name = event["task"]
        if name not in waiting:
            continue
        reason = json.loads(event["data"])["reason"]
        if not reason.endswith(MISSING):
            continue
        if rows is None:
            rows, gates = store.tasks(), store.gates()
        row = rows[name]
        edges = review_edges(row)
        if not eligible(row) or len(edges) < 2 or reason != row["reason"] or reason_key(reason, edges) is None:
            continue
        key = trial_key(row, edges)
        lesson = prior_lesson(trials, key, row)
        result = check(store, row, edges, rows, gates, reason)
        if result is None:
            return None
        first, candidate, expected, outcome = result
        support = [(parent, kind, rows[parent]["digest"], fingerprint(rows[parent]["result"]), gates.get((parent, kind)))
                   for parent, kind in sorted(edges)]
        signature = fingerprint([key, support, candidate, expected, outcome])
        advice = lesson is not None and outcome == "retained"
        if any(trial["signature"] == signature and (trial["target"] == name if advice else trial["outcome"] != "reused")
               for trial in trials):
            return None
        trial = {"wave": stop, "block": event["seq"], "at": tip["at"], "target": name, "key": key, "signature": signature,
                 "baseline": list(first), "candidate": [list(edge) for edge in candidate], "oracle_count": len(expected),
                 "outcome": "reused" if advice else outcome}
        if advice:
            trial.update(from_wave=lesson["wave"], from_task=lesson["target"])
        state["discarded"] += int(len(trials) == HISTORY_LIMIT)
        state["trials"] = [*trials[-(HISTORY_LIMIT - 1):], trial]
        return before, json_text(state)
    return None


def status(store, rows, gates):
    """Project current advice from a coherent read; never count a lookup as adoption."""
    try:
        state = load(store, encoded_state(store))
        trials = state["trials"]
        actions = []
        if trials:
            for row in rows.values():
                if not eligible(row):
                    continue
                edges = review_edges(row)
                if len(edges) < 2:
                    continue
                lesson = prior_lesson(trials, trial_key(row, edges), row)
                if lesson is None:
                    continue
                result = check(store, row, edges, rows, gates)
                if result and result[3] == "retained":
                    actions.append({"target": row["id"], "from_wave": lesson["wave"], "from_task": lesson["target"],
                                    "review_gates": [list(edge) for edge in result[1]]})
                    if len(actions) == ACTION_LIMIT:
                        break
        return {"state": "observed" if trials else "awaiting_evidence", "trials": trials[-12:],
                "actions": actions, "discarded": state["discarded"]}
    except ERRORS:
        return {"state": "observer_unavailable", "trials": [], "actions": [], "discarded": 0}

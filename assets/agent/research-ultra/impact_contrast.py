"""Admission of a preregistered, independently signed, one-change comparison."""

from decimal import Decimal
from hashlib import sha256 as digest
import json
from pathlib import Path
import re
import sqlite3
import time

from run import local_file, sha256, verify_receipt
from scientific_discovery import checked_custodian, verify_review_signature
from task_protocol import fingerprint, ident, json_text, keys, require

PURPOSE = "research-ultra/impact-contrast/v1"
COMPARE_FIELDS = ("head", "seed", "timeout_seconds", "gpu", "input_sha256", "required_artifacts", "platform", "runner_python")
SCALAR = re.compile(r"-?[0-9]{1,16}(?:\.[0-9]{1,12})?\Z")
SCHEMA = """CREATE TABLE IF NOT EXISTS impact_contrasts(
    id TEXT PRIMARY KEY, outcome TEXT NOT NULL, event TEXT NOT NULL, role TEXT NOT NULL,
    plan TEXT NOT NULL, digest TEXT NOT NULL, at_ns INTEGER NOT NULL,
    report TEXT, review TEXT, revoked REAL,
    UNIQUE(outcome,event,role), FOREIGN KEY(outcome,event,role) REFERENCES links(outcome,event,role)) WITHOUT ROWID"""


def number(value):
    require(isinstance(value, str) and SCALAR.fullmatch(value), "measurements must be bounded decimal strings")
    return Decimal(value)


def checked_label(value, name, cap=160):
    require(isinstance(value, str) and 0 < len(value) <= cap and value.isprintable(), f"invalid {name}")
    return value


def read_bounded(path):
    with path.open("rb") as stream:
        data = stream.read(65537)
    require(len(data) <= 65536, "contrast metadata exceeds 64 KiB")
    return data


def declared_receipt(project, location):
    require(isinstance(location, str) and len(location) <= 320, "use a declared project-relative receipt directory")
    canonical, path = local_file(project, location)
    require(canonical == location and path.is_relative_to(project) and path != project and
            not path.is_relative_to(project / ".ru-tasks"), "receipt must be in the declared project share")
    return path


def receipt(project, location, metric, unit, artifact, at_ns):
    folder = declared_receipt(project, location)
    require(verify_receipt(folder)["integrity_verified"], "comparison arm lacks a verified run receipt")
    _, spec_file = local_file(folder, "spec.json")
    _, result_file = local_file(folder, "result.json")
    spec_bytes, result_bytes = read_bounded(spec_file), read_bounded(result_file)
    spec, result = json.loads(spec_bytes), json.loads(result_bytes)
    require(type(spec.get("started_at_unix_ns")) is int and at_ns <= spec["started_at_unix_ns"], "comparison arm predates registration")
    require(artifact in result["artifacts"], "planned measurement artifact is absent")
    _, output = local_file(folder, f"artifacts/{artifact}")
    measured = json.loads(read_bounded(output))
    keys(measured, "metric unit value", "measurement")
    require(measured.get("metric") == metric and measured.get("unit") == unit, "measurement identity or unit changed")
    require(sha256(output) == result["artifacts"][artifact]["sha256"], "measurement bytes changed during validation")
    identity = {"spec_sha256": digest(spec_bytes).hexdigest(), "result_sha256": digest(result_bytes).hexdigest()}
    return spec, identity, number(measured.get("value"))


class Contrasts:
    def __init__(self, db, project):
        self.db = db
        self.project = project
        self.available = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='impact_contrasts'").fetchone() is not None
        self.cache = {}

    def row(self, name):
        require(self.available, "no impact comparison has been registered")
        row = self.db.execute("SELECT * FROM impact_contrasts WHERE id=?", (ident(name),)).fetchone()
        require(row is not None, "unknown impact comparison")
        return row

    def plan(self, raw):
        keys(raw, "id outcome event role metric unit direction minimum variant artifact pairs evaluator", "impact comparison declaration")
        name, outcome, event, role = (checked_label(raw.get(key), key, 384) for key in ("id", "outcome", "event", "role"))
        require(ident(name) == name, "use a canonical comparison ID")
        require(self.db.execute("SELECT 1 FROM links WHERE outcome=? AND event=? AND role=?", (outcome, event, role)).fetchone(),
                "comparison must bind an explicit contribution link")
        metric, unit = checked_label(raw.get("metric"), "metric"), checked_label(raw.get("unit"), "unit")
        variant = raw.get("variant")
        keys(variant, "index baseline candidate", "intervention")
        require(type(variant.get("index")) is int and 1 <= variant["index"] < 256, "choose a fixed non-executable argument index")
        left, right = (checked_label(variant.get(side), "intervention argument") for side in ("baseline", "candidate"))
        require(left != right, "comparison arms must differ at the registered argument")
        require(raw.get("direction") in ("higher", "lower") and number(raw.get("minimum")) > 0, "freeze a direction and positive effect threshold")
        artifact = checked_label(raw.get("artifact"), "measurement artifact", 220)
        require(local_file(self.project, artifact)[0] == artifact, "use a canonical measurement artifact path")
        custodian = checked_custodian(raw.get("evaluator"))
        pairs = raw.get("pairs")
        require(isinstance(pairs, list) and 2 <= len(pairs) <= 8, "register two to eight paired units")
        previous = self.db.execute("SELECT plan,digest,revoked FROM impact_contrasts WHERE id=?", (name,)).fetchone() if self.available else None
        if previous is not None:
            require(previous["plan"] == json_text(raw) and previous["revoked"] is None, "comparison ID already has a frozen declaration")
            return {"contrast": name, "plan": previous["digest"], "metric": metric, "unit": unit, "pairs": len(pairs)}
        used, names = set(), set()
        for pair in pairs:
            keys(pair, "id baseline candidate", "comparison pair")
            case = ident(pair.get("id"))
            require(case not in names, "duplicate comparison unit")
            names.add(case)
            for side in ("baseline", "candidate"):
                path = declared_receipt(self.project, pair.get(side))
                require(path not in used and not path.exists(), "use distinct receipt directories that do not yet exist")
                used.add(path)
        require(custodian["casesSha256"] == fingerprint(pairs), "evaluator authority must bind the exact paired inventory")
        self.db.execute(SCHEMA)
        self.available = True
        at_ns = time.time_ns()
        seal = fingerprint([PURPOSE, raw, at_ns])
        self.db.execute("INSERT INTO impact_contrasts(id,outcome,event,role,plan,digest,at_ns) VALUES(?,?,?,?,?,?,?)",
                        (name, outcome, event, role, json_text(raw), seal, at_ns))
        return {"contrast": name, "plan": seal, "metric": metric, "unit": unit, "pairs": len(pairs)}

    def compare(self, row, signed):
        plan = json.loads(row["plan"])
        require(fingerprint([PURPOSE, plan, row["at_ns"]]) == row["digest"], "comparison plan fingerprint changed")
        keys(signed, "purpose plan pairs", "signed comparison")
        require(signed.get("purpose") == PURPOSE and signed.get("plan") == row["digest"], "review does not name this frozen comparison")
        reviewed = signed.get("pairs")
        require(isinstance(reviewed, list) and len(reviewed) == len(plan["pairs"]), "review must cover the complete paired inventory")
        seeds, runs, deltas = set(), set(), []
        variant, metric, unit = plan["variant"], plan["metric"], plan["unit"]
        index = variant["index"]
        for pair, mark in zip(plan["pairs"], reviewed, strict=True):
            keys(mark, "id baseline candidate independent_acceptance", "paired review")
            require(mark.get("id") == pair["id"] and mark.get("independent_acceptance") is True, "pair lacks independent acceptance")
            before, after = (receipt(self.project, pair[side], metric, unit, plan["artifact"], row["at_ns"])
                             for side in ("baseline", "candidate"))
            base, base_id, base_value = before
            trial, trial_id, trial_value = after
            require(base_id == mark.get("baseline") and trial_id == mark.get("candidate"), "signed run receipt identities changed")
            require(all(base[field] == trial[field] for field in COMPARE_FIELDS), "execution conditions are unmatched")
            pair_ids = {base["id"], trial["id"]}
            require(base["seed"] not in seeds and len(pair_ids) == 2 and runs.isdisjoint(pair_ids), "comparison run or seed was reused")
            runs.update(pair_ids)
            seeds.add(base["seed"])
            a, b = base["argv"], trial["argv"]
            require(isinstance(a, list) and isinstance(b, list) and index < len(a) and index < len(b) and
                    a[index] == variant["baseline"] and b[index] == variant["candidate"] and
                    a[:index] == b[:index] and a[index+1:] == b[index+1:], "more than the registered intervention changed")
            delta = trial_value - base_value
            deltas.append(delta if plan["direction"] == "higher" else -delta)
        threshold = number(plan["minimum"])
        if all(value >= threshold for value in deltas):
            effect = "positive"
        elif all(value <= -threshold for value in deltas):
            effect = "negative"
        elif all(abs(value) < threshold for value in deltas):
            effect = "none"
        else:
            effect = "unknown"
        return {"contrast": row["id"], "plan": row["digest"], "effect": effect, "pairs": len(deltas), "metric": metric, "unit": unit,
                "mean_favorable_difference": str(sum(deltas) / len(deltas)), "minimum": plan["minimum"]}

    def accept(self, raw, grade):
        keys(raw, "id signed signature", "independent comparison receipt")
        row = self.row(raw.get("id"))
        require(row["revoked"] is None, "comparison has been revoked")
        plan = json.loads(row["plan"])
        signed, signature = raw.get("signed"), raw.get("signature")
        verify_review_signature(plan["evaluator"]["publicKey"], signed, signature)
        result = self.compare(row, signed)
        require(grade is not None and grade["status"] in ("accepted", "matched_comparison"),
                "comparison requires current independent validation of the linked action")
        review, report = json_text({"signed": signed, "signature": signature}), json_text(result)
        require(row["review"] in (None, review), "registered comparison already has an immutable review")
        if row["review"] is None:
            changed = self.db.execute("UPDATE impact_contrasts SET review=?,report=? WHERE id=? AND review IS NULL AND revoked IS NULL",
                                      (review, report, row["id"]))
            require(changed.rowcount == 1, "comparison review changed during acceptance")
        return result

    def revoke(self, name):
        row = self.row(name)
        if row["revoked"] is None:
            self.db.execute("UPDATE impact_contrasts SET revoked=? WHERE id=?", (time.time(), row["id"]))
        return {"contrast": row["id"], "revoked": True}

    def current(self, link):
        if not self.available:
            return None
        key = link["outcome"], link["event"], link["role"]
        if key not in self.cache:
            row = self.db.execute("""SELECT * FROM impact_contrasts WHERE outcome=? AND event=? AND role=?
                                     AND report IS NOT NULL AND revoked IS NULL""", key).fetchone()
            result = None
            if row is not None:
                try:
                    proof = self.compare(row, json.loads(row["review"])["signed"])
                    if proof["effect"] != "unknown" and json_text(proof) == row["report"]:
                        result = proof
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                    pass
            self.cache[key] = result
        return self.cache[key]

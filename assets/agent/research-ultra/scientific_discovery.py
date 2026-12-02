"""Frozen scientific hypotheses and experiment evidence on the project task ledger."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections import defaultdict
from fractions import Fraction
from hashlib import sha256
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from experiment_design import RESOURCES, evaluate, identifiers, resource_limits
from research_evidence import Evidence, label
from task_protocol import (
    COLLAB_KIND, COLLAB_SCOPE, DIGEST, TaskError, bindings, bounded_int, fingerprint, gate_reason, ident, input_error,
    json_text, keys, local_process, project_file, require, safe_env,
)

MODES = ("exploration", "investigation", "confirmation")
LEGACY_MODE = "investigation"
AXES = ("code", "math", "mechanism", "fairness", "statistics", "conclusion")
FAILURES = ("mechanism", "design", "implementation", "data", "capacity", "optimization", "statistics", "evaluation", "inconclusive")
DIFFERENCE = re.compile(r"-?[0-9]{1,20}(?:\.[0-9]{1,16})?\Z")
REVIEW_NAMESPACE = "research-ultra/science-review/v1"
REVIEW_KEY = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]{68}\Z")
SEALED_REVIEWS = """CREATE TABLE IF NOT EXISTS ru_sealed_reviews(
    task TEXT NOT NULL REFERENCES tasks(id), kind TEXT NOT NULL, revision INTEGER NOT NULL,
    path TEXT NOT NULL, sha256 TEXT NOT NULL,
    PRIMARY KEY(task,kind,revision,path,sha256)) WITHOUT ROWID"""
TABLES = (
    """CREATE TABLE IF NOT EXISTS ru_questions(id TEXT PRIMARY KEY, body TEXT NOT NULL,
        parent TEXT REFERENCES ru_questions(id))""",
    """CREATE TABLE IF NOT EXISTS ru_experiments(id TEXT PRIMARY KEY, body TEXT NOT NULL, digest TEXT NOT NULL,
        question TEXT NOT NULL REFERENCES ru_questions(id), task TEXT NOT NULL UNIQUE REFERENCES tasks(id),
        parent TEXT REFERENCES ru_experiments(id), alpha INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ru_experiments_question ON ru_experiments(question)",
    """CREATE UNIQUE INDEX IF NOT EXISTS ru_science_one_use_seal ON ru_experiments(json_extract(body,'$.custodian.casesSha256'))
        WHERE json_type(body,'$.custodian')='object'""",
    """CREATE TRIGGER IF NOT EXISTS ru_science_checked_review BEFORE INSERT ON gates
        WHEN new.kind IN ('acceptance','evidence') AND EXISTS (SELECT 1 FROM ru_experiments
          WHERE task=new.task AND digest IS NOT json_extract(new.data,'$.science_protocol'))
        BEGIN SELECT RAISE(ABORT,'scientific review requires a checked protocol'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_science_requires_driver BEFORE UPDATE OF state ON tasks
        WHEN old.state='queued' AND new.state IN ('running','external','claimed')
         AND EXISTS (SELECT 1 FROM ru_experiments WHERE task=new.id
                     AND digest IS NOT json_extract(new.allocation,'$.science_protocol'))
        BEGIN SELECT RAISE(ABORT,'scientific task requires the 0.2 discovery admission checks'); END""",
)
RPG_FENCES = (
    """CREATE TRIGGER IF NOT EXISTS ru_rpg_admission BEFORE UPDATE OF state ON tasks
        WHEN old.state='queued' AND new.state IN ('running','external','claimed')
        AND EXISTS (SELECT 1 FROM ru_experiments WHERE task=new.id AND json_type(body,'$.rpg')='object'
                    AND json_extract(body,'$.rpg.digest') IS NOT json_extract(new.allocation,'$.rpg_authority'))
        BEGIN SELECT RAISE(ABORT,'governed experiments need the current RPG driver'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_rpg_attestation BEFORE INSERT ON gates
        WHEN new.kind IN ('acceptance','evidence') AND EXISTS (SELECT 1 FROM ru_experiments
            WHERE task=new.task AND json_type(body,'$.rpg')='object'
            AND json_extract(body,'$.rpg.digest') IS NOT json_extract(new.data,'$.rpg_authority'))
        BEGIN SELECT RAISE(ABORT,'governed review needs the current RPG driver'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_rpg_successor BEFORE INSERT ON ru_experiments
        WHEN json_type(new.body,'$.rpg') IS NOT 'object' AND EXISTS (
            SELECT 1 FROM ru_experiments WHERE id=new.parent AND json_type(body,'$.rpg')='object')
        BEGIN SELECT RAISE(ABORT,'governed successor needs the current RPG driver'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_rpg_registration BEFORE INSERT ON ru_experiments
        WHEN json_type(new.body,'$.rpg') IS NOT 'object' AND json_type(new.body,'$.custodian') IS NOT 'object'
            AND EXISTS (SELECT 1 FROM settings WHERE key='rpg_catalog') AND NOT EXISTS (
                SELECT 1 FROM ru_experiments WHERE id=new.parent AND json_type(body,'$.rpg')='object')
        BEGIN SELECT RAISE(ABORT,'governed registration needs the current RPG driver'); END""",
)

def verify_review_signature(public_key, signed, signature):
    require(isinstance(signature, str) and len(signature) <= 4096 and signature.isascii() and
            signature.startswith("-----BEGIN SSH SIGNATURE-----\n"), "invalid OpenSSH review signature")
    executable = shutil.which("ssh-keygen")
    require(executable, "OpenSSH ssh-keygen is required to validate an independent review")
    with TemporaryDirectory(prefix="ru-review-") as directory:
        root = Path(directory)
        allowed, seal = root / "allowed_signers", root / "report.sig"
        allowed.write_text(f"research-evaluator {public_key}\n", encoding="ascii", newline="\n")
        seal.write_text(signature, encoding="ascii", newline="\n")
        env = safe_env()
        if os.name == "nt" and (program_data := os.environ.get("PROGRAMDATA")):
            env["PROGRAMDATA"] = program_data  # Windows OpenSSH requires this at startup.
        try:
            verified = subprocess.run([executable, "-Y", "verify", "-f", str(allowed), "-I", "research-evaluator",
                                       "-n", REVIEW_NAMESPACE, "-s", str(seal)], input=json_text(signed).encode("ascii"),
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, env=env)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise TaskError("OpenSSH could not validate the review signature") from error
        require(verified.returncode == 0, "review signature does not match the registered evaluator")


def checked_custodian(raw):
    keys(raw, "publicKey evaluatorSha256 casesSha256", "independent evaluator authority")
    public_key = raw.get("publicKey")
    require(isinstance(public_key, str) and REVIEW_KEY.fullmatch(public_key), "provide an OpenSSH Ed25519 key without its comment")
    for key in ("evaluatorSha256", "casesSha256"):
        require(isinstance(raw.get(key), str) and DIGEST.fullmatch(raw[key]), f"{key} must be a SHA-256 digest")
    return raw


def paired_evidence(rows, alpha):
    """An e-process for a single frozen directional paired-sign null."""
    require(isinstance(rows, list) and 0 < len(rows) <= 256, "expected 1..256 paired units")
    units = set()
    current = Fraction(1)
    first_crossing, total, signs = None, Fraction(0), [0, 0, 0]
    for index, item in enumerate(rows, 1):
        keys(item, "unit difference", "paired unit")
        unit = ident(item.get("unit"))
        require(unit not in units, "paired unit was reused")
        units.add(unit)
        value = item.get("difference")
        require(isinstance(value, str) and DIFFERENCE.fullmatch(value), "difference must be a bounded decimal string")
        effect = Fraction(value)
        total += effect
        sign = (effect > 0) - (effect < 0)
        signs[sign + 1] += 1
        current *= Fraction(2 + sign, 2)
        if first_crossing is None and current * alpha >= 1_000_000:
            first_crossing = index
    return {"paired_units": len(units), "mean_difference": str(total / len(units)), "negative": signs[0], "ties": signs[1],
            "positive": signs[2], "e_value": str(current), "alpha_ppm": alpha, "first_crossing": first_crossing}


def requested_mode(data):
    if "mode" not in data:
        return None
    mode = data["mode"]
    require(mode in MODES, "experiment mode must be exploration, investigation, or confirmation")
    return mode


def confirmation_plan(raw, spec):
    keys(raw, "baseline keyAblations ablations seeds corroboration metric uncertainty", "confirmation plan")
    baseline = raw.get("baseline")
    keys(baseline, "method matching rationale", "confirmation baseline")
    baseline = {field: label(baseline.get(field), 520, f"baseline {field}") for field in ("method", "matching", "rationale")}
    coverage = identifiers(raw.get("keyAblations"))
    require(1 <= len(coverage) <= 32 and all(ident(name) == name for name in coverage),
            "declare 1..32 canonical key ablation IDs")
    ablations = raw.get("ablations")
    require(isinstance(ablations, dict) and ablations.keys() == coverage, "confirmation must cover every key ablation exactly")
    ablations = {name: label(plan, 520, "ablation plan") for name, plan in ablations.items()}
    seeds = raw.get("seeds")
    require(isinstance(seeds, list) and 2 <= len(seeds) <= 256, "confirmation requires 2..256 distinct seeds")
    seeds = [bounded_int(seed, 0, 2**53 - 1, "seed") for seed in seeds]
    require(len(seeds) == len(set(seeds)), "confirmation requires distinct seeds")
    corroboration = raw.get("corroboration")
    keys(corroboration, "task basis", "independent corroboration")
    task = ident(corroboration.get("task"))
    require(any(dep["task"] == task and dep["require"] == "acceptance" for dep in spec["deps"]),
            "independent corroboration requires an explicit acceptance dependency")
    corroboration = {"task": task, "basis": label(corroboration.get("basis"), 520, "basis for independent corroboration")}
    metric = raw.get("metric")
    keys(metric, "name unit", "confirmation metric")
    metric = {field: label(metric.get(field), 120, f"metric {field}") for field in ("name", "unit")}
    uncertainty = raw.get("uncertainty")
    keys(uncertainty, "method conditions", "confirmation uncertainty")
    uncertainty = {field: label(uncertainty.get(field), 520, f"uncertainty {field}") for field in ("method", "conditions")}
    return {"baseline": baseline, "keyAblations": sorted(coverage), "ablations": ablations, "seeds": seeds,
            "corroboration": corroboration, "metric": metric, "uncertainty": uncertainty}


class Discovery:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.evidence = Evidence(store)

    def ready(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_questions'").fetchone() is not None

    def setup(self):
        for statement in TABLES:
            self.db.execute(statement)

    def registration(self, task, event, data, origin):
        if origin is not None:
            from research_project import validate_origin

            session, root, *_ = validate_origin(origin)
            data = {**data, "session": session, "root": root}
        self.store.event(task, event, data)

    def question(self, data, *, origin=None):
        keys(data, "id question scope hypotheses parent alphaPpm importantPairs knowledgeScope", "research question")
        name = ident(data.get("id"))
        family_alpha = bounded_int(data.get("alphaPpm", 50000), 0, 250000, "total alpha in parts per million")
        raw = data.get("hypotheses")
        require(isinstance(raw, list) and 2 <= len(raw) <= 12, "declare 2..12 competing hypotheses")
        hypotheses, seen = {}, set()
        for entry in raw:
            keys(entry, "id mechanism conditions falsifier risk analogy", "hypothesis")
            key = ident(entry.get("id"))
            require(key not in hypotheses, "duplicate hypothesis ID")
            hypothesis = {field: label(entry.get(field), 560, field) for field in ("mechanism", "conditions", "falsifier")}
            normalized = tuple(" ".join(value.casefold().split()) for value in hypothesis.values())
            require(normalized not in seen, "duplicate mechanism, conditions and falsifier")
            seen.add(normalized)
            risk = entry.get("risk", "ordinary")
            require(risk in ("ordinary", "high"), "risk must be ordinary or high")
            hypothesis["risk"] = risk
            if "analogy" in entry:
                analogy = entry["analogy"]
                keys(analogy, "source invariant targetAssumption counterexample", "analogy transfer")
                hypothesis["analogy"] = {field: label(analogy.get(field), 360, field) for field in
                                          ("source", "invariant", "targetAssumption", "counterexample")}
            hypotheses[key] = hypothesis
        pairs = data.get("importantPairs", [])
        require(isinstance(pairs, list) and len(pairs) <= 66, "expected pairs of important rival hypotheses")
        important = set()
        for pair in pairs:
            rivals = identifiers(pair)
            require(len(rivals) == 2 and rivals <= hypotheses.keys(), "important pairs must name two registered hypotheses")
            important.add(tuple(sorted(rivals)))
        self.setup()
        parent = ident(data["parent"]) if "parent" in data else None
        if parent:
            _, prior_question = self.load_question(parent)
            # Revised hypotheses remain part of the same multiple-comparison budget family.
            require(family_alpha == prior_question["alphaPpm"], "revisions retain the family's alpha allocation")
            family = prior_question["family"]
        else:
            family = name
        normalized = {"question": label(data.get("question"), 520, "scientific question"),
                      "scope": label(data.get("scope"), 520, "scientific scope"), "family": family,
                      "hypotheses": hypotheses, "alphaPpm": family_alpha}
        if important:
            normalized["importantPairs"] = sorted(important)
        if "knowledgeScope" in data:
            from research_knowledge import scope_tags
            scope = data["knowledgeScope"]
            keys(scope, "topics facts", "question knowledge scope")
            normalized["knowledgeScope"] = {"topics": scope_tags(scope.get("topics"), required=True),
                                            "facts": scope_tags(scope.get("facts", []))}
        require(self.db.execute("SELECT 1 FROM ru_questions WHERE id=?", (name,)).fetchone() is None, "question ID is already registered")
        self.db.execute("INSERT INTO ru_questions VALUES(?,?,?)", (name, json_text(normalized), parent))
        self.registration(None, "science_question_registered", {"question": name, "parent": parent}, origin)
        return {"question": name, "hypotheses": list(hypotheses)}

    def load_question(self, name):
        require(self.ready(), "no research questions are registered")
        row = self.db.execute("SELECT body,parent FROM ru_questions WHERE id=?", (name,)).fetchone()
        require(row is not None, "unknown research question")
        return row["parent"], json.loads(row["body"])

    def experiment(self, data, *, allow_custodian=False, origin=None):
        keys(data, "id question task parent intervention controls stop outcomes predictions upper evidence pairedSign custodian "
                   "design knowledge mode mechanism math confirmation goal", "scientific experiment")
        mode = requested_mode(data)
        exploration = mode == "exploration"
        require(mode is not None or not data.keys() & {"mechanism", "math", "confirmation"},
                "mode must be explicit when supplying mode-specific preregistration fields")
        require(mode == "confirmation" or "confirmation" not in data, "confirmation plan requires confirmation mode")
        name, question, task = (ident(data.get(field)) for field in ("id", "question", "task"))
        _, design = self.load_question(question)
        shared_ref = data.get("design")
        if "design" in data:
            require(isinstance(shared_ref, list) and len(shared_ref) == 2, "design must name a linked knowledge version")
            self.evidence.refs([shared_ref])
            body = self.evidence.row(ident(shared_ref[0]), shared_ref[1])
            require("shared" in body and "knowledgeScope" in design and "custodian" not in data,
                    "shared designs require a scoped, unsealed question and a current knowledge link")
            from research_knowledge import Knowledge
            card = Knowledge(self.store).resolve_pin(body["shared"])
            application = card.get("application", {})
            scope = design["knowledgeScope"]
            require("design" in application and not set(scope["topics"]).isdisjoint(application["topics"]) and
                    set(application["requires"]) <= set(scope["facts"]) and set(scope["facts"]).isdisjoint(application["excludes"]),
                    "shared design requires matching declared scope conditions")
            proposal = application["design"]
            require(not proposal.keys() & data.keys(), "shared design freezes the intervention, controls, outcomes and predictions")
            data = {**data, **proposal}
        require(self.db.execute("SELECT 1 FROM ru_experiments WHERE id=? OR task=?", (name, task)).fetchone() is None,
                "experiment ID or execution task has already been used")
        row = self.store.tasks().get(task)
        require(row is not None and row["state"] == "queued", "preregister before the task starts")
        require(shared_ref is None or not row["approved"], "bind the shared design before approving its execution task")
        parent = ident(data["parent"]) if "parent" in data else None
        if parent:
            node = self.db.execute("SELECT question FROM ru_experiments WHERE id=?", (parent,)).fetchone()
            require(node is not None and self.load_question(node["question"])[1]["family"] == design["family"],
                    "parent experiment must belong to the same question family")
        outcomes = identifiers(data.get("outcomes"))
        require(2 <= len(outcomes) <= 16 and all(ident(x) == x for x in outcomes), "declare 2..16 canonical outcome labels")
        predictions = data.get("predictions", {} if exploration else None)
        if exploration:
            require(isinstance(predictions, dict) and predictions.keys() <= design["hypotheses"].keys(),
                    "exploratory predictions must refer to registered hypotheses")
        else:
            require(isinstance(predictions, dict) and predictions.keys() == design["hypotheses"].keys(),
                    "predict outcomes for every frozen hypothesis")
        predicted = set()
        for values in predictions.values():
            possible = identifiers(values)
            require(possible <= outcomes, "prediction falls outside the registered outcome space")
            predicted.add(frozenset(possible))
        if mode in ("investigation", "confirmation"):
            require(len(predicted) > 1, "formal predictions must distinguish at least two rival hypotheses")
        upper = data.get("upper")
        keys(upper, "seconds quota gpu_seconds", "experiment resource ceiling")
        require(upper.keys() == set(RESOURCES), "declare seconds, quota and gpu_seconds ceilings")
        resource_limits(upper, allow_unknown=mode is None)
        controls = data.get("controls", {} if exploration else None)
        keys(controls, "positive negative", "experimental controls")
        controls = {key: label(controls.get(key), 420, f"{key} control") for key in
                    (controls if exploration else ("positive", "negative"))}
        paired = data.get("pairedSign")
        require(not exploration or paired is None, "paired sign inference requires a formal mode")
        alpha = 0
        if paired is not None:
            keys(paired, "alphaPpm conditions unit units", "paired sign analysis")
            alpha = bounded_int(paired.get("alphaPpm"), 1, 250000, "allocated alpha in parts per million")
            prior_alpha = self.db.execute("SELECT coalesce(sum(e.alpha),0) FROM ru_experiments e JOIN ru_questions q ON q.id=e.question "
                                          "WHERE json_extract(q.body,'$.family')=?", (design["family"],)).fetchone()[0]
            require(alpha + prior_alpha <= design["alphaPpm"], "question family has insufficient alpha allocation")
            units = paired.get("units")
            require(isinstance(units, list) and 0 < len(units) <= 256 and all(ident(item) == item for item in units) and
                    len(set(units)) == len(units), "freeze 1..256 distinct ordered paired units")
            paired = {"alphaPpm": alpha, "conditions": label(paired.get("conditions"), 520, "conditional null and fresh paired units"),
                      "unit": label(paired.get("unit"), 80, "difference unit"), "units": units}
        mode_fields = {}
        if mode is not None:
            mode_fields["mode"] = mode
            for field in ("mechanism", "math"):
                if not exploration or field in data:
                    mode_fields[field] = label(data.get(field), 520, f"preregistered {field}")
        if mode == "confirmation":
            plan = confirmation_plan(data.get("confirmation"), row["spec"])
            corroborator = self.db.execute("SELECT json_extract(body,'$.mode') FROM ru_experiments WHERE task=?",
                                           (plan["corroboration"]["task"],)).fetchone()
            require(corroborator is None or corroborator[0] != "exploration",
                    "exploration cannot serve as independent confirmation corroboration")
            mode_fields["confirmation"] = plan
        elif exploration:
            require(self.db.execute("SELECT 1 FROM ru_experiments WHERE json_extract(body,'$.confirmation.corroboration.task')=?",
                                    (task,)).fetchone() is None, "exploration cannot serve as independent confirmation corroboration")
        if "goal" in data:
            from research_goals import Goals

            mode_fields["goal"] = Goals(self.store).bind_experiment(data["goal"])
        existing = self.evidence.required(task)
        refs = self.evidence.refs(data.get("evidence", [])) if "evidence" in data else existing
        if shared_ref is not None and shared_ref not in refs:
            refs = self.evidence.refs([*refs, shared_ref])
        require(not existing or refs == existing, "experiment evidence must match the task's immutable evidence")
        self.evidence.check(refs, verify=True)
        if not existing:
            self.evidence.bind(task, refs)
        body = {"intervention": label(data.get("intervention"), 520, "intervention"),
                "stop": label(data.get("stop"), 420, "stopping rule"), "controls": controls, "outcomes": sorted(outcomes),
                "predictions": predictions, "upper": upper, "evidence": refs, "task_digest": row["digest"], "pairedSign": paired,
                **mode_fields}
        if shared_ref is not None:
            body["design"] = shared_ref
        if "custodian" in data:
            require("knowledge" not in data, "sealed evaluator registration uses its own frozen evidence scope")
            require(allow_custodian, "register evaluator authority using the operator CLI")
            if self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_harness_arms'").fetchone():
                require(self.db.execute("SELECT 1 FROM ru_harness_arms WHERE task=?", (task,)).fetchone() is None,
                        "a Harness development arm cannot become a sealed evaluation")
            custodian = checked_custodian(data["custodian"])
            require(self.db.execute("SELECT 1 FROM ru_experiments WHERE json_extract(body,'$.custodian.casesSha256')=?",
                                    (custodian["casesSha256"],)).fetchone() is None, "sealed case inventory has already been enrolled")
            body["custodian"] = custodian
        else:
            from research_assets import freeze_principles

            pins = freeze_principles(self.store, task, origin, data.get("knowledge", []))
            if pins is not None:
                body["rpg"] = pins
                for statement in RPG_FENCES:
                    self.db.execute(statement)
        digest = fingerprint([self.store.setting(COLLAB_SCOPE), question, name, task, parent, body])
        self.db.execute("INSERT INTO ru_experiments VALUES(?,?,?,?,?,?,?)", (name, json_text(body), digest, question, task, parent, alpha))
        declared = {"experiment": name, "protocol": digest}
        if mode is not None:
            declared["mode"] = mode
        if "goal" in body:
            declared["goal"] = body["goal"]
        self.registration(task, "science_experiment_registered", {"question": question, **declared}, origin)
        return {**declared, **({"rpg": body["rpg"]} if "rpg" in body else {})}

    def admission(self, row, *, verify_governance=False, allocation=None):
        node = self.db.execute("SELECT body,digest FROM ru_experiments WHERE task=?", (row["id"],)).fetchone()
        if node is None:
            return None, None
        spec = row["spec"]
        body = json.loads(node["body"])
        from research_goals import Goals

        goals = Goals(self.store)
        binding = body.get("goal")
        blocker = (goals.execution_blocker(binding) if binding else None) or goals.task_hold(row["id"])
        if blocker:
            return node["digest"], blocker
        if (verify_governance or allocation is not None) and "rpg" in body:
            from research_assets import check_governed_experiment

            try:
                check_governed_experiment(self.store, body["rpg"])
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
                return node["digest"], str(error)[:160] if isinstance(error, TaskError) else "governance authority could not be verified"
            if allocation is not None:
                allocation["rpg_authority"] = body["rpg"]["digest"]
        seconds, quota, gpu_seconds = resource_limits(body["upper"], allow_unknown=True)
        if None in (seconds, quota, gpu_seconds):
            return node["digest"], "scientific resource ceiling is unverified"
        if spec["argv"] is not None and (seconds < spec["timeout"] or
                spec["gpu"] and gpu_seconds < spec["timeout"] * spec["gpu"]["count"]):
            return node["digest"], "scientific resource ceiling cannot cover the declared timeout and device count"
        return node["digest"], None

    def verdict(self, node, body, rows, gates, *, authorize=True):
        task = rows[node["task"]]
        state = task["state"]
        if state != "succeeded":
            return {"state": state, "reason": task["reason"]}
        try:
            require(body["task_digest"] == task["digest"], "task declaration changed")
            required = self.evidence.required(task["id"])
            self.evidence.check(required, verify=True)
            bound, error = bindings(self.store, task, rows, gates, verify=True, authorize=authorize)
            require(not error and bound == task["result"]["bindings"], error or "execution dependencies changed")
            if (task["id"], "acceptance") in gates and (task["id"], "evidence") in gates:
                return {"state": "conflicting_reviews", "reason": "independent reviews disagree; reconcile the gates"}
            kind = "acceptance" if (task["id"], "acceptance") in gates else "evidence"
            mark = gates.get((task["id"], kind))
            if not mark:
                return {"state": "awaiting_scientific_review"}
            if mark.get("science_protocol") != node["digest"]:
                return {"state": "awaiting_scientific_review"}
            require(gate_reason(self.store.project, task, {"task": task["id"], "require": kind}, gates, verify=True) is None,
                    "acceptance is no longer current")
            result = self.parse_review(node, body, mark, task["result"])
            result["authority"] = "signed_custodian" if body.get("custodian") else "operator_attestation"
            return result
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
            return {"state": "invalid_evidence", "reason": str(error)[:200]}

    def parse_review(self, node, body, mark, completion, *, verify_seal=False):
        with project_file(self.store.project, mark["path"]).open("rb") as source:
            data = source.read(65537)
        require(len(data) <= 65536, "scientific review exceeds 64 KiB")
        require(sha256(data).hexdigest() == mark["sha256"], "scientific review changed during reading")
        review = json.loads(data)
        custodian = body.get("custodian")
        if custodian:
            keys(review, "signed signature", "sealed scientific review")
            signed = review.get("signed")
            keys(signed, "review evaluatorSha256 casesSha256 completion", "signed scientific verdict")
            require(signed.get("evaluatorSha256") == custodian["evaluatorSha256"] and signed.get("casesSha256") == custodian["casesSha256"] and
                    signed.get("completion") == fingerprint(completion), "signed review does not bind the frozen evaluator, cases, and result")
            if verify_seal:
                verify_review_signature(custodian["publicKey"], signed, review.get("signature"))
            review = signed.get("review")
        keys(review, "protocol checks outcome failure note pairs evidence", "independent scientific review")
        require(review.get("protocol") == node["digest"], "review does not bind the frozen protocol")
        check = review.get("checks")
        require(isinstance(check, dict) and check.keys() == set(AXES), "review must resolve all six scientific checks")
        for axis, finding in check.items():
            keys(finding, "passed witness observation", f"{axis} review")
            require(type(finding.get("passed")) is bool, f"{axis} requires a Boolean decision")
            witness = finding.get("witness")
            require(isinstance(witness, str) and (witness in completion["artifacts"] or
                    witness == "deliverable" and "deliverable_sha256" in completion), f"{axis} witness is outside the verified result")
            label(finding.get("observation"), 400, f"{axis} observation")
        note = label(review.get("note"), 560, "review rationale")
        refs = self.evidence.refs(review.get("evidence", []))
        require(all(ref in body["evidence"] for ref in refs), "review cites material outside the frozen experiment evidence")
        self.evidence.check(refs, verify=True)
        if not all(finding["passed"] for finding in check.values()):
            require(review.get("failure") in FAILURES, "classify the rejected claim")
            return {"state": "rejected", "checks": check, "failure": review["failure"], "note": note, "evidence": refs}
        outcome = review.get("outcome")
        require(outcome in body["outcomes"], "outcome is not registered")
        if node["alpha"]:
            pairs = review.get("pairs")
            statistics = paired_evidence(pairs, node["alpha"])
            units = body["pairedSign"]["units"]
            require([item["unit"] for item in pairs] == units[:len(pairs)] and (len(pairs) == len(units) or
                    statistics["first_crossing"] == len(pairs)), "paired results do not match the frozen order or valid stopping rule")
            return {"state": "paired_reviewed", "checks": check, "outcome": outcome, "note": note,
                    "evidence": refs, "statistics": statistics}
        require("pairs" not in review, "paired inference must be preregistered")
        return {"state": "accepted", "checks": check, "outcome": outcome, "note": note, "evidence": refs}

    def check_attestation(self, task, kind, mark, completion):
        if not self.ready():
            return None
        node = self.db.execute("SELECT * FROM ru_experiments WHERE task=?", (task,)).fetchone()
        if node is None:
            return None
        body = json.loads(node["body"])
        if "rpg" in body:
            from research_assets import check_governed_experiment

            check_governed_experiment(self.store, body["rpg"])
            mark["rpg_authority"] = body["rpg"]["digest"]
        self.evidence.check(body["evidence"], verify=True)
        verdict = self.parse_review(node, body, mark, completion, verify_seal=True)
        if kind == "acceptance":
            require(verdict["state"] in ("accepted", "paired_reviewed"),
                    "scientific checks rejected the claim. Record the review with the evidence gate")
        else:
            require(verdict["state"] == "rejected", "use the acceptance gate for a passing scientific review")
        return node["digest"]

    def _preserve_reviews(self, task, kind, *marks):
        """Record both sides of a gate change inside its write transaction."""
        if not self.ready() or not self.db.execute("SELECT 1 FROM ru_experiments WHERE task=? "
                "AND json_type(body,'$.custodian')='object'", (task,)).fetchone():
            return
        self.db.execute(SEALED_REVIEWS)
        self.db.executemany("INSERT OR IGNORE INTO ru_sealed_reviews VALUES(?,?,?,?,?)",
                            ((task, kind, mark.get("revision", 0), mark["path"], mark["sha256"])
                             for mark in marks if mark is not None))

    def sealed_inventory(self):
        names, paths, digests = set(), set(), set()
        if not self.ready():
            return names, paths, digests
        for row in self.db.execute("""SELECT e.task,json_extract(e.body,'$.custodian') AS seal,t.spec,t.result
                FROM ru_experiments e JOIN tasks t ON t.id=e.task WHERE json_type(e.body,'$.custodian')='object'"""):
            names.add(row["task"])
            seal, spec = json.loads(row["seal"]), json.loads(row["spec"])
            paths.update(path.casefold() for path in (*spec["inputs"], *spec["artifacts"]))
            if spec["receipt"]:
                paths.add(spec["receipt"].casefold())
            digests.update((seal["casesSha256"], seal["evaluatorSha256"]))
            digests.update(spec["inputs"].values())
            if row["result"]:
                digests.update(json.loads(row["result"]).get("artifacts", {}).values())
        if names:
            for row in self.db.execute("SELECT g.data FROM gates g JOIN ru_experiments e ON e.task=g.task "
                                       "WHERE json_type(e.body,'$.custodian')='object'"):
                gate = json.loads(row["data"])
                paths.add(gate["path"].casefold())
                digests.add(gate["sha256"])
            if self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_sealed_reviews'").fetchone():
                for path, digest in self.db.execute("SELECT path,sha256 FROM ru_sealed_reviews"):
                    paths.add(path.casefold())
                    digests.add(digest)
            # Older releases recorded a digest, but no path, for displaced reviews.
            digests.update(row[0] for row in self.db.execute("""SELECT json_extract(v.data,'$.sha256')
                FROM events v JOIN ru_experiments e ON e.task=v.task
                WHERE v.name='gate_attested' AND json_type(e.body,'$.custodian')='object'"""))
        return names, paths, digests

    @staticmethod
    def protects(path, digest, paths, digests):
        if digest in digests:
            return True
        if not path:
            return False
        folded = path.casefold()
        return folded in paths or any(str(parent) in paths for parent in PurePosixPath(folded).parents)

    def development_exclusions(self, rows, *, inventory=None, gates=None):
        names, paths, digests = self.sealed_inventory() if inventory is None else inventory
        if not names:
            return set()
        excluded = set(names)
        nodes = self.db.execute("SELECT id,task,parent FROM ru_experiments").fetchall()
        owners = {node[0]: node[1] for node in nodes}
        downstream, outputs = defaultdict(set), defaultdict(list)
        path_users, digest_users = defaultdict(set), defaultdict(set)

        def material(task, path, digest, *, output=False):
            if self.protects(path, digest, paths, digests):
                excluded.add(task)
            folded = PurePosixPath(path.casefold()) if path else None
            if folded is not None:
                for prefix in (folded, *folded.parents):
                    path_users[prefix].add(task)
            if digest is not None:
                digest_users[digest].add(task)
            if output:
                outputs[task].append((folded, digest))

        for _, task, parent in nodes:
            if parent is not None:
                downstream[owners[parent]].add(task)
        for name, row in rows.items():
            spec = row["spec"]
            for path, digest in spec["inputs"].items():
                material(name, path, digest)
            if spec["parent"] is not None:
                downstream[spec["parent"]].add(name)
            for dep in spec["deps"]:
                downstream[dep["task"]].add(name)
            artifacts = (row["result"] or {}).get("artifacts", {})
            for path in spec["artifacts"]:
                material(name, path, artifacts.get(path), output=True)
            if spec["receipt"]:
                material(name, spec["receipt"], None, output=True)
        for (task, _), mark in (self.store.gates() if gates is None else gates).items():
            material(task, mark["path"], mark["sha256"], output=True)
        # Follow the frozen lineage even for a record whose own source file is public.
        for task, path, digest in self.db.execute("""WITH RECURSIVE sources(task,record,version) AS (
                SELECT task,record,version FROM ru_task_evidence
                UNION
                SELECT s.task,json_extract(p.value,'$[0]'),json_extract(p.value,'$[1]')
                FROM sources s JOIN ru_evidence e ON e.record=s.record AND e.version=s.version,
                     json_each(e.body,'$.requires') p)
                SELECT s.task,json_extract(e.body,'$.path'),json_extract(e.body,'$.sha256')
                FROM sources s JOIN ru_evidence e ON e.record=s.record AND e.version=s.version"""):
            material(task, path, digest)
        pending = list(excluded)
        while pending:
            source = pending.pop()
            children = downstream[source]
            for path, digest in outputs.get(source, ()):
                children.update(path_users.get(path, ()))
                children.update(digest_users.get(digest, ()))
            for child in children - excluded:
                excluded.add(child)
                pending.append(child)
        return excluded

    def status(self, data, *, reserved=None, choose=False, public_only=False):
        keys(data, "question remaining mode goal" + ("" if choose else " experiment"), "discovery view")
        mode_filter = requested_mode(data)
        name = ident(data.get("question"))
        exact = ident(data["experiment"]) if "experiment" in data else None
        parent, question = self.load_question(name)
        remaining = data.get("remaining")
        keys(remaining, "seconds quota gpu_seconds", "remaining budget")
        budget = resource_limits(remaining)
        from research_goals import Goals, goal_scope

        goals = Goals(self.store)
        scope = goal_scope(data["goal"]) if "goal" in data else None
        selection = {"question": name, **({"goal": scope} if scope else {})}
        scope_blocker = goals.execution_blocker(scope) if scope else None
        if choose and scope_blocker:
            return {"state": "goal_blocked", **selection, "reason": scope_blocker}
        rows, gates = self.store.tasks(), self.store.gates()
        excluded = self.development_exclusions(rows, gates=gates) if choose or public_only or scope else set()
        if reserved in rows and rows[reserved]["state"] == "running" and rows[reserved]["started"] is None:
            rows[reserved]["state"] = "queued"
        if exact is None:
            nodes = self.db.execute("SELECT * FROM ru_experiments WHERE question=? ORDER BY rowid", (name,))
        else:
            nodes = self.db.execute("SELECT * FROM ru_experiments WHERE question=? AND id=?", (name, exact))
        experiments, tests, outcomes, links, blocked, executable = [], [], {}, [], set(), set()
        reviews, outstanding, exploratory = [], [], []
        goal_blockers = {(scope["id"], scope["revision"]): scope_blocker} if scope else {}
        local_exploration = []
        for node in nodes:
            protected = node["task"] in excluded
            if protected and (choose or public_only):
                continue
            body = json.loads(node["body"])
            mode = body.get("mode", LEGACY_MODE)
            if mode_filter is not None and mode != mode_filter:
                continue
            binding = body.get("goal")
            bound_scope = (binding["id"], binding["revision"]) if binding else None
            if scope and bound_scope != (scope["id"], scope["revision"]):
                continue
            if binding and bound_scope not in goal_blockers:
                goal_blockers[bound_scope] = goals.execution_blocker(binding)
            goal_blocker = goal_blockers.get(bound_scope)
            exploration = mode == "exploration"
            row = rows[node["task"]]
            local = (not protected and not goal_blocker and not node["alpha"] and local_process(row["spec"]) and
                     body["upper"]["quota"] == body["upper"]["gpu_seconds"] == 0)
            result = self.verdict(node, body, rows, gates, authorize=False)
            if local and not exploration and result["state"] in ("awaiting_scientific_review", "conflicting_reviews"):
                outstanding.append(node["id"])
            key = node["id"]
            experiments.append({"id": key, "parent": node["parent"], "task": node["task"], "protocol": node["digest"],
                                **body, "mode": mode, "result": result})
            if goal_blocker:
                experiments[-1]["ledger_blocker"] = goal_blocker
            elif result["state"] == "invalid_evidence" and result.get("reason"):
                experiments[-1]["ledger_blocker"] = result["reason"]
            if rows[node["task"]]["state"] == "succeeded":
                completion = rows[node["task"]]["result"]
                experiments[-1]["review_target"] = {"completion": fingerprint(completion), "artifacts": completion["artifacts"],
                                                    "receipt": completion["receipt"]}
            if protected or goal_blocker:
                continue
            if not exploration and result["state"] == "accepted":
                outcomes[key] = result["outcome"]
                reviews.append([node["digest"], fingerprint(rows[node["task"]]["result"]), gates[(node["task"], "acceptance")]["revision"]])
                for hypothesis, possible in body["predictions"].items():
                    links.append({"experiment": key, "hypothesis": hypothesis,
                                  "relation": "compatible" if result["outcome"] in possible else "contradicts"})
            if result["state"] == "queued":
                blocker = ("awaiting task approval" if row["spec"]["kind"] != COLLAB_KIND and not row["approved"] else
                           bindings(self.store, row, rows, gates, verify=True, authorize=False)[1] or
                           self.admission(row, verify_governance=True)[1] or input_error(self.store.project, row["spec"]))
                if blocker:
                    experiments[-1]["ledger_blocker"] = blocker
                    blocked.add(key)
                elif exploration:
                    ceiling = resource_limits(body["upper"])
                    if all(needed <= available for needed, available in zip(ceiling, budget)):
                        exploratory.append((ceiling, key))
                        if local:
                            local_exploration.append((ceiling, key))
                elif local:
                    executable.add(key)
            if not exploration and not node["alpha"] and result["state"] in ("accepted", "queued"):
                tests.append({"id": key, "predictions": body["predictions"], "upper": body["upper"]})
        plan = {"schema": 1, "hypotheses": list(question["hypotheses"]), "remaining_budget": remaining,
                "tests": tests, "accepted_outcomes": outcomes, "important_pairs": question.get("importantPairs", [])}
        if choose or scope and exact is None:
            step = {"state": "no_executable_step", **selection}
            if scope_blocker:
                step = {"state": "goal_blocked", **selection, "reason": scope_blocker}
            elif outstanding:
                step = {"state": "awaiting_independent_review", **selection, "experiments": sorted(outstanding)}
            else:
                selected = [test for test in tests if test["id"] in outcomes or test["id"] in executable]
                require(len(executable) <= 32, "bound adaptive selection to at most 32 eligible local experiments")
                decision = evaluate({**plan, "tests": selected}, adaptive=True).get("adaptive") if selected else None
                if decision is None and local_exploration:
                    # Exploration has a bounded resource order and carries no elimination policy.
                    decision = {"test": min(local_exploration)[1]}
                if decision is not None:
                    node = next(item for item in experiments if item["id"] == decision["test"])
                    step = {"state": "selected", **selection, "task": node["task"], "protocol": node["protocol"],
                            "mode": node["mode"], "accepted_reviews": fingerprint(reviews if node["mode"] != "exploration" else []),
                            **decision}
            if choose:
                return step
        frontier = evaluate(plan) if tests else None
        eligible = [test for test in tests if test["id"] not in blocked] if blocked else tests
        ready = evaluate({**plan, "tests": eligible}) if blocked and eligible else frontier if eligible else None
        report = {"project": self.store.setting(COLLAB_SCOPE), "id": name, "parent": parent, **question,
                  "mode": mode_filter or "all", "visibility": "public" if public_only else "operator",
                  "status": "visible" if experiments else "no_visible_experiments",
                  "experiments": experiments, "relations": links, "frontier": frontier,
                  "ledger_frontier": ready["frontier"] if ready else [],
                  "exploration_frontier": [key for _, key in sorted(exploratory)], "next_action": None}
        selected_mode = {"mode": mode_filter} if mode_filter is not None else {}
        if not experiments:
            report["next_action"] = {"tool": "research_project", "operation": "science_experiment",
                                     "data": {"question": name, **selected_mode}}
        elif exact is None:
            report["next_action"] = {"tool": "research_lookup", "operation": "discovery",
                                     "data": {**selection, **selected_mode, "remaining": remaining, "experiment": experiments[0]["id"]}}
        if scope:
            report["goal"] = scope
            if exact is None:
                report["research_step"] = step
            if scope_blocker:
                report["goal_blocker"] = scope_blocker
        from research_knowledge import Knowledge

        knowledge_scope = question.get("knowledgeScope")
        knowledge = Knowledge(self.store).discover(knowledge_scope)
        report.update(knowledgeScope=knowledge_scope, knowledge_status=knowledge["status"], knowledge_matches=knowledge["matches"])
        return report

    def snapshot(self):
        if not self.ready():
            return []
        return [dict(row) for row in self.db.execute("""SELECT q.id, q.parent, count(e.id) AS experiments
            FROM ru_questions q LEFT JOIN ru_experiments e ON e.question=q.id GROUP BY q.id ORDER BY q.rowid DESC LIMIT 8""")]

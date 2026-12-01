"""Contribution CLI contracts over native envelopes and committed project records."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from hashlib import sha256 as hash_bytes

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "assets" / "agent" / "research-ultra"
sys.path.insert(0, str(TOOLS))

from impact_contrast import PURPOSE
from research_network import Network
from research_project import Project
from scientific_discovery import AXES, REVIEW_NAMESPACE
from task_protocol import Store, attest, fingerprint, json_text, sha256


class ImpactContract(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ru-impact-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.database = self.root / "observatory.sqlite"
        scoped = ("OMP_RU_KNOWLEDGE_DB", "OMP_RU_NETWORK_DB", "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK", "OMP_RU_HEALTH_LOG")
        for key in scoped:
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ.pop(key))
        self.env = {key: value for key, value in os.environ.items() if key not in scoped}
        self.origins = (
            {"session": "root", "root": "root", "native": "Main", "role": "main", "depth": 0},
            {"session": "worker", "root": "root", "native": "Peer", "role": "research-collaborator",
             "depth": 1, "parent": "Main"},
        )

    def cli(self, *args, data=None, release="test-rc.1", ok=True, jsonl=False, project=None, database=None):
        command = [sys.executable, "-B", str(TOOLS / "research_impact.py"), "--db", str(database or self.database),
                   "--project", str(project or self.project), "--release", release, *args]
        result = subprocess.run(command, input=json.dumps(data) if data is not None else None,
                                env=self.env, encoding="utf-8", capture_output=True, timeout=5)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return [json.loads(line) for line in result.stdout.splitlines()] if jsonl else json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        return json.loads(result.stderr)["error"]

    def local(self, index, operation, **data):
        with Store(self.project, create=True) as store, store.tx():
            project = Project(store, setup=operation == "join")
            actor, main = project.participant(self.origins[index], join=operation == "join")
            return project.execute(actor, main, operation, data)

    def finish(self, task):
        claim = self.local(1, "claim", task=task)
        self.local(1, "finish", task=task, fence=claim["fence"], result=f"private deliverable for {task}")

    def locator(self, name, task=None):
        with Store(self.project, read_only=True) as store:
            row = store.db.execute("SELECT seq FROM events WHERE name=? AND task IS ? ORDER BY seq DESC LIMIT 1", (name, task)).fetchone()
            self.assertIsNotNone(row)
            return f"ledger:{row[0]}"

    @staticmethod
    def envelope(identity, phase, **extra):
        return {"id": identity, "at": 1767225600.5, "module": "model", "operation": identity, "phase": phase,
                "session": "session-1", "actor": "Main", "role": "research reviewer", "depth": 0, "effort": "high",
                "source": "native", "locator": f"native:{identity}", "coverage": "assistant_usage", **extra}

    def test_workstation_incidents_keep_release_and_ignore_torn_record(self):
        log = self.root / "release-health.jsonl"
        self.env["OMP_RU_HEALTH_LOG"] = str(log)
        self.assertEqual(self.cli("health")["state"], "unset")
        rows = [dict(schema=1, id=f"release-health:{i:032x}", at=1767225600 + i, release=version,
                     component="skill-resources", phase=phase, code="missing-guide") for i, (version, phase) in enumerate((
            ("1.0.0", "detected"), ("1.0.1", "remediated"), ("1.0.1", "recovered")))]
        log.write_text("\n".join(map(json.dumps, rows)), encoding="ascii")
        reply = self.cli("health", "--component", "skill-resources")
        self.assertTrue(reply["partial"])
        self.assertEqual(reply["events"], rows[1::-1])
        with log.open("a", encoding="ascii") as stream:
            stream.write("!\n" + json.dumps(rows[-1]) + "\n")
        self.assertEqual(self.cli("health", "--phase", "recovered", "--version", "1.0.1")["events"], [rows[-1]])
        self.assertFalse(self.database.exists())

    def test_ingest_retry_dedup_and_model_measurement_coverage(self):
        prepared = self.envelope("prepared", "prepared", source="native-provider", coverage="preparation_only")
        headers = self.envelope("headers", "headers", source="native-provider", coverage="response_headers", operation="response:id")
        failed = self.envelope("failed", "http_failed", source="native-provider", coverage="response_headers")
        metered = self.envelope("metered", "metered", usage={"input": 10, "cache_read": 0, "reference_cost": None})
        partial = self.envelope("partial", "metered", usage={"output": 3})
        batch = [prepared, headers, failed, metered, partial]
        self.assertEqual(self.cli("ingest", data=batch + [prepared]), {"inserted": 5, "duplicates": 1})
        self.assertEqual(self.cli("ingest", data=batch), {"inserted": 0, "duplicates": 5})
        report = self.cli("report")
        self.assertEqual(report["coverage"]["model"], {"prepared": 1, "headers": 1, "http_failed": 1, "metered": 2, "retry": 0})
        self.assertIsNone(report["modules"][0]["logical_operations"])
        metrics = report["coverage"]["model_usage"]
        self.assertEqual(metrics["input"], {"total": 10, "known": 1, "unreported": 1})
        self.assertEqual(metrics["cache_read"], {"total": 0, "known": 1, "unreported": 1})
        self.assertEqual(metrics["reference_cost"], {"total": None, "known": 0, "unreported": 2})
        with_date = self.cli("query", "--date", "2026-01-01", "--version", "test-rc.1", "--limit", "2")
        self.assertEqual(len(with_date["events"]), 2)
        self.assertTrue(with_date["truncated"])
        self.assertEqual(self.cli("query", "--date", "2026-01-02")["events"], [])
        newer = self.envelope("newer", "metered")
        self.cli("ingest", data=[newer], release="test-rc.2")
        self.assertEqual([item["id"] for item in self.cli("query", "--version", "test-rc.2")["events"]], ["newer"])
        self.assertIn("different observation", self.cli("ingest", data=[dict(metered, phase="other", usage=None)], ok=False))
        self.assertIn("invalid event fields", self.cli("ingest", data=[dict(prepared, body="private detail")], ok=False))
        self.assertIn("reserved", self.cli("ingest", data=[dict(prepared, id="ledger:90")], ok=False))
        self.assertIn("up to 256", self.cli("ingest", data=[prepared] * 257, ok=False))

    def test_sync_outcome_roles_revocation_and_false_attribution(self):
        self.local(0, "join")
        self.local(1, "join")
        evidence = self.project / "measurement.txt"
        evidence.write_text("private measurement body\n", encoding="utf-8")
        review = self.project / "independent-review.txt"
        review.write_text("private reviewer rationale\n", encoding="utf-8")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({"id": "measurement", "expected": 0, "subject": "test result",
                "acquisition": "observation", "unit": "sample", "category": "result", "path": evidence.name,
                "sha256": sha256(evidence), "lines": [1, 1]})
        self.local(0, "define", tasks=[{"id": "baseline", "work": "Record a baseline"},
            {"id": "unrelated", "work": "Run a separate action"},
            {"id": "followup", "work": "Use the fixed baseline and measurement", "evidence": [["measurement", 1]],
             "deps": [{"task": "baseline", "require": "execution"}]}])
        for task in ("baseline", "unrelated", "followup"):
            self.finish(task)
        with Store(self.project) as store:
            attest(store, "followup", "acceptance", review.name)
            attest(store, "unrelated", "acceptance", review.name)
        source = self.locator("research_task_finish", "baseline")
        downstream = self.locator("research_task_finish", "followup")
        other = self.locator("research_task_finish", "unrelated")
        witness = self.locator("gate_attested", "followup")
        other_review = self.locator("gate_attested", "unrelated")
        evidence_event = self.locator("evidence_published")
        self.assertGreater(self.cli("sync")["inserted"], 0)
        self.assertEqual(self.cli("sync")["inserted"], 0)
        self.assertEqual(self.cli("query", "--version", "test-rc.1")["events"], [])
        self.assertEqual({row["release"] for row in self.cli("query")["events"]}, {"unknown"})
        contribution = {"id": "finding", "effect": "positive", "links": [
            {"event": source, "role": "primary", "downstream": downstream, "review": witness},
            {"event": evidence_event, "role": "enabling", "downstream": downstream, "review": witness}]}
        unreviewed = {**contribution, "links": [{key: value for key, value in link.items() if key != "review"}
                                                for link in contribution["links"]]}
        self.assertEqual({item["level"] for item in self.cli("attribute", data=unreviewed)["links"]}, {2})
        self.assertEqual({item["level"] for item in self.cli("attribute", data=contribution)["links"]}, {3})
        self.assertEqual(self.cli("attribute", data=contribution)["effect"], "positive")
        report = self.cli("report", "--level", "E3")
        self.assertEqual(report["outcomes"]["positive"], 1)
        self.assertEqual({(item["module"], item["outcomes"]["positive"]) for item in report["modules"]}, {("todo", 1), ("knowledge", 1)})
        false = self.cli("attribute", data={"id": "false", "effect": "negative", "links": [
            {"event": source, "role": "corrective", "downstream": other, "review": other_review}]})["links"][0]
        self.assertEqual((false["level"], false["effect"], false["declared_effect"]), (1, "unknown", "negative"))
        wrong_review = self.cli("attribute", data={"id": "wrong-review", "effect": "none", "links": [
            {"event": source, "role": "uncertain", "downstream": downstream, "review": other_review}]})["links"][0]
        self.assertEqual((wrong_review["level"], wrong_review["status"]), (2, "acceptance_unverified"))
        with Store(self.project) as store:
            attest(store, "followup", "acceptance", None)
        revoked = self.cli("chain", "finding")
        self.assertEqual(revoked["coverage"]["local_state"], "stale")
        self.assertEqual({item["level"] for item in revoked["chain"]["outcomes"]}, {2})
        self.assertEqual(self.cli("query", "--level", "E3")["events"], [])
        self.assertEqual(self.cli("query", "--level", "E4")["events"], [])
        exported = self.cli("export", jsonl=True)
        text = json.dumps(exported)
        for marker in ("private deliverable", "private measurement body", "private reviewer rationale"):
            self.assertNotIn(marker, text)
        self.assertTrue(self.cli("check")["ok"])

    def test_aligned_mail_is_distinct_from_reply_and_acknowledgment(self):
        lead = self.local(0, "join")["actor"]
        worker = self.local(1, "join")["actor"]
        first = self.local(0, "send", to=worker, key="first", text="private first message")["message"]
        second = self.local(1, "send", to=lead, key="reply", replyTo=first, text="private reply")["message"]
        self.local(1, "ack", messages=[first])
        self.cli("sync")
        events = self.cli("query", "--module", "communication")["events"]
        originals = {item["message"]: item for item in events if item["phase"] == "message_committed"}
        self.assertEqual(originals[second]["reply_to"], first)
        acknowledgments = [item for item in events if item["phase"] == "messages_acknowledged"]
        self.assertEqual([item["messages"] for item in acknowledgments], [[first]])
        reply = self.cli("attribute", data={"id": "reply", "effect": "none", "links": [
            {"event": originals[first]["id"], "role": "collaborative", "downstream": originals[second]["id"]}]})
        self.assertEqual(reply["links"][0]["level"], 2)
        self.assertNotIn("private", json.dumps(self.cli("export", jsonl=True)))
        [rollup] = self.cli("report", "--module", "communication")["modules"]
        self.assertEqual(rollup["logical_operations"], 2)

    def test_network_scope_uses_exact_local_participation(self):
        bank_path = self.root / "network.sqlite"
        local, peer, other = self.project, self.root / "peer", self.root / "other"
        peer.mkdir()
        other.mkdir()
        origin = self.origins[0]
        with Network(bank_path, local, create=True) as bank:
            bank.enroll("local-scope")
            recipient = bank.run(origin, "touch", {})["actor"]
        with Network(bank_path, peer) as bank:
            bank.enroll("peer-scope")
            sender = bank.run({**origin, "session": "peer-native", "root": "peer-native"}, "touch", {})["actor"]
        with Network(bank_path, other) as bank:
            bank.enroll("other-scope")
            unrelated = bank.run(origin, "touch", {})["actor"]
            bank.grant("peer-scope", "other-scope", {"message"})
            bank.grant("peer-scope", "local-scope", {"message"})
        with Network(bank_path, peer) as bank:
            peer_origin = {**origin, "session": "peer-native", "root": "peer-native"}
            message = bank.run(peer_origin, "send", {"key": "addressed", "to": recipient, "text": "private addressed"})["message"]
            outside = bank.run(peer_origin, "send", {"key": "outside", "to": unrelated, "text": "private unrelated"})["message"]
        with Network(bank_path, local) as bank:
            reply = bank.run(origin, "send", {"key": "reply", "to": sender, "replyTo": message, "text": "private response"})["message"]
        self.env["OMP_RU_NETWORK_DB"] = str(bank_path)
        self.assertGreater(self.cli("sync")["network_inserted"], 0)
        self.assertEqual(self.cli("sync")["network_inserted"], 0)
        result = self.cli("query", "--project-id", "local-scope", "--source", "network")
        self.assertEqual(result["coverage"]["network_state"], "current")
        events = {item["message"]: item for item in result["events"] if item["phase"] == "message"}
        self.assertEqual(set(events), {message, reply})
        self.assertNotIn(outside, events)
        self.assertIsNone(events[message]["session"])
        self.assertEqual(events[reply]["session"], origin["session"])
        self.assertNotIn("private", json.dumps(self.cli("export", jsonl=True)))

    def test_peer_view_requires_impact_grant_and_excludes_private_mail(self):
        bank_path = self.root / "network.sqlite"
        self.env["OMP_RU_NETWORK_DB"] = str(bank_path)
        other = self.root / "other"
        other.mkdir()
        scope = hash_bytes(os.path.normcase(str(other)).encode("utf-8")).hexdigest()[:32]
        database = self.root / f"impact-{scope}.sqlite"
        origin = self.origins[0]
        remote_origin = {**origin, "root": "source-remote", "session": "source-remote"}
        with Network(bank_path, self.project, create=True) as bank:
            bank.enroll("local")
            recipient = bank.run(origin, "touch", {})["actor"]
        with Network(bank_path, other) as bank:
            bank.enroll("remote")
            bank.grant("local", "remote", {"discover", "message"})
            bank.run(remote_origin, "touch", {})
            sent = bank.run(remote_origin, "send", {"to": recipient, "key": "scope", "text": "Sensitive project mail"})["message"]
        self.cli("ingest", "--sync", project=other, database=database, data=[self.envelope("peer-metered", "metered", usage={"input": 15})])
        self.assertIn("unauthorized", self.cli("report", "--project-id", "remote", ok=False))
        with Network(bank_path, self.project) as bank:
            bank.grant("local", "remote", {"discover", "message", "impact"})
            self.assertEqual(bank.run(origin, "inbox", {"message": sent})["message"]["body"], "Sensitive project mail")
        snapshot = sha256(database)
        report = self.cli("report", "--project-id", "remote")
        self.assertEqual(report["coverage"]["audience"], "shared_metadata")
        self.assertEqual(report["coverage"]["model_usage"]["input"]["total"], 15)
        events = self.cli("query", "--project-id", "remote")["events"]
        self.assertEqual([row["id"] for row in events], ["peer-metered"])
        self.assertEqual(self.cli("chain", "peer-metered", "--project-id", "remote")["chain"]["events"], events)
        self.assertEqual(sha256(database), snapshot)
        with Network(bank_path, self.project) as bank:
            bank.grant("local", "remote", {"discover", "message"})
        self.assertIn("unauthorized", self.cli("query", "--project-id", "remote", ok=False))

    def test_independently_rejected_science_is_counted_as_negative(self):
        self.local(0, "join")
        self.local(1, "join")
        self.local(0, "define", tasks=[{"id": "experiment", "work": "Test a matched rank contrast"}])
        self.local(0, "science_question", id="rank", question="What happens to rank?", scope="frozen matrices",
                   hypotheses=[{"id": "stable", "mechanism": "redundancy", "conditions": "mask one column", "falsifier": "rank falls"},
                               {"id": "lower", "mechanism": "unique support", "conditions": "mask one column", "falsifier": "rank retained"}])
        proposal = self.local(0, "science_experiment", id="contrast", task="experiment", question="rank", intervention="Mask one column",
                              controls={"positive": "rank-one matrix", "negative": "zero matrix"}, stop="Compute both fixed cases",
                              outcomes=["held", "fell"], predictions={"stable": ["held"], "lower": ["fell"]},
                              upper={"seconds": 5, "quota": 0, "gpu_seconds": 0})
        self.finish("experiment")
        review = self.project / "independent-rejection.json"
        checks = {axis: {"passed": axis != "fairness", "witness": "deliverable", "observation": "Fixed independent check"} for axis in AXES}
        review.write_text(json_text({"protocol": proposal["protocol"], "checks": checks, "failure": "design", "note": "Missing the matched control"}), encoding="utf-8")
        with Store(self.project) as store:
            attest(store, "experiment", "evidence", review.name)
        self.cli("sync")
        links = [{"event": self.locator("science_experiment_registered", "experiment"), "role": "primary",
                 "downstream": self.locator("research_task_finish", "experiment"), "review": self.locator("gate_attested", "experiment")}]
        approved = self.cli("attribute", data={"id": "outcome", "effect": "negative", "category": "unfair_baseline", "links": links})["links"][0]
        self.assertEqual((approved["level"], approved["effect"], approved["category"]), (3, "negative", "unfair_baseline"))
        self.assertEqual(self.cli("report")["outcomes"]["negative"], 1)
        with Store(self.project) as store:
            attest(store, "experiment", "evidence", None)
        self.assertEqual(self.cli("report")["outcomes"]["unverified"], 1)

    def test_message_attribution_requires_exact_recipient_read_and_committed_citation(self):
        bank_path = self.root / "collaboration.sqlite"
        other = self.root / "released"
        other.mkdir()
        lead = self.origins[0]
        peer = {**lead, "session": "sender", "root": "sender"}
        with Network(bank_path, self.project, create=True) as bank:
            bank.enroll("target")
            recipient = bank.run(lead, "touch", {})["actor"]
        with Network(bank_path, other) as bank:
            bank.enroll("origin")
            bank.run(peer, "touch", {})
            bank.grant("target", "origin", {"message"})
            message = bank.run(peer, "send", {"to": recipient, "key": "source", "text": "Scoped private message"})["message"]
        self.env["OMP_RU_NETWORK_DB"] = str(bank_path)
        derived = {"id": "derived", "work": "Check the received boundary condition", "fromNetwork": message}
        with patch.dict(os.environ, {"OMP_RU_NETWORK_DB": str(bank_path)}):
            self.local(0, "join")
            self.local(1, "join")
            with self.assertRaisesRegex(ValueError, "open the exact network message"):
                self.local(0, "define", tasks=[derived])
            with Network(bank_path, self.project) as bank:
                bank.run(lead, "inbox", {"message": message})
            self.local(0, "define", tasks=[derived, {"id": "unrelated", "work": "Apply another calculation"}])
            self.finish("derived")
            (self.project / "independent-check.txt").write_text("Recomputed from the frozen source.", encoding="utf-8")
            with Store(self.project) as store:
                attest(store, "derived", "acceptance", "independent-check.txt")
        self.cli("sync")
        source = f"network:{message}"
        event = self.locator("research_task_defined", "derived")
        mark = self.locator("gate_attested", "derived")
        links = [{"event": source, "role": "enabling", "downstream": event}]
        self.assertEqual(self.cli("attribute", data={"id": "transfer", "effect": "positive", "links": links})["links"][0]["level"], 2)
        links[0]["review"] = mark
        grade = self.cli("attribute", data={"id": "transfer", "effect": "positive", "links": links})["links"][0]
        self.assertEqual((grade["level"], grade["effect"]), (3, "positive"))
        false = self.cli("attribute", data={"id": "coincidence", "effect": "positive", "links": [links[0] | {
                         "downstream": self.locator("research_task_defined", "unrelated")}]})["links"][0]
        self.assertEqual((false["level"], false["effect"]), (1, "unknown"))
        with Network(bank_path, other) as bank:
            bank.grant("target", "origin", set())
        self.assertEqual(self.cli("chain", "transfer")["chain"]["outcomes"][0]["level"], 1)

    def comparison_arm(self, unit, side, seed, value):
        folder = self.project / "matched" / f"{unit}-{side}"
        artifact = folder / "artifacts/metrics.json"
        artifact.parent.mkdir(parents=True)
        artifact.write_text(json_text({"metric": "elapsed-controlled", "unit": "seconds", "value": value}), encoding="utf-8")
        spec = {"schema": 1, "id": f"{unit}-{side}", "head": "a" * 40, "clean_before": True, "seed": seed,
                "timeout_seconds": 2, "gpu": None, "argv": ["oracle", f"--{side}"], "required_artifacts": ["metrics.json"],
                "input_sha256": {"frozen.txt": "b" * 64}, "platform": sys.platform, "runner_python": sys.version.split()[0],
                "started_at_unix_ns": time.time_ns()}
        spec_file, result_file = folder / "spec.json", folder / "result.json"
        spec_file.write_text(json_text(spec), encoding="utf-8")
        result = {key: spec[key] for key in ("id", "head", "seed")}
        result.update(status="succeeded", exit_code=0, spec_sha256=sha256(spec_file), checkout_changed=False,
                      changed_inputs=[], missing_artifacts=[], artifacts={"metrics.json": {"bytes": artifact.stat().st_size,
                                                                                           "sha256": sha256(artifact)}})
        for stream in ("stdout", "stderr"):
            log = folder / f"{stream}.log"
            log.write_bytes(b"")
            result[f"{stream}_sha256"] = sha256(log)
        result_file.write_text(json_text(result), encoding="utf-8")
        return {"spec_sha256": sha256(spec_file), "result_sha256": sha256(result_file)}

    def comparison_links(self, declared_effect, roles=("primary",)):
        self.local(0, "join")
        self.local(1, "join")
        self.local(0, "define", tasks=[{"id": "reference", "work": "Freeze the reference result"},
                   {"id": "downstream", "work": "Use the frozen reference", "deps": [{"task": "reference", "require": "execution"}]}])
        for task in ("reference", "downstream"):
            self.finish(task)
        review = self.project / "operator-check.txt"
        review.write_text("Independent deterministic comparison witness", encoding="utf-8")
        with Store(self.project) as store:
            attest(store, "downstream", "acceptance", review.name)
        self.cli("sync")
        event = self.locator("research_task_finish", "reference")
        downstream = self.locator("research_task_finish", "downstream")
        review = self.locator("gate_attested", "downstream")
        self.cli("attribute", data={"id": "controlled-action", "effect": declared_effect, "links": [
            {"event": event, "role": role, "downstream": downstream, "review": review} for role in roles]})
        return event

    def signed_comparison(self, event, candidate_value, *, contrast="speed-pair", role="primary"):
        ssh = shutil.which("ssh-keygen")
        self.assertIsNotNone(ssh, "OpenSSH is required by the signed comparison contract")
        private = self.root / f"{contrast}-ed25519"
        subprocess.run([ssh, "-q", "-t", "ed25519", "-N", "", "-f", str(private)], check=True, timeout=4, capture_output=True)
        public = " ".join(private.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        units = (f"{contrast}-first", f"{contrast}-second")
        pairs = [{"id": unit, "baseline": f"matched/{unit}-baseline", "candidate": f"matched/{unit}-candidate"} for unit in units]
        registered = self.cli("contrast-plan", data={"id": contrast, "outcome": "controlled-action", "event": event, "role": role,
                 "metric": "elapsed-controlled", "unit": "seconds", "direction": "lower", "minimum": "0.5", "artifact": "metrics.json",
                 "variant": {"index": 1, "baseline": "--baseline", "candidate": "--candidate"}, "pairs": pairs,
                 "evaluator": {"publicKey": public, "evaluatorSha256": "c" * 64, "casesSha256": fingerprint(pairs)}})
        evidence = [{"id": pair["id"], "baseline": self.comparison_arm(pair["id"], "baseline", i, "3"),
                     "candidate": self.comparison_arm(pair["id"], "candidate", i, candidate_value), "independent_acceptance": True}
                    for i, pair in enumerate(pairs, 1)]
        signed = {"purpose": PURPOSE, "plan": registered["plan"], "pairs": evidence}
        content = self.root / contrast
        content.write_bytes(json_text(signed).encode("ascii"))
        subprocess.run([ssh, "-Y", "sign", "-f", str(private), "-n", REVIEW_NAMESPACE, str(content)],
                       check=True, timeout=4, capture_output=True)
        return {"id": contrast, "signed": signed, "signature": content.with_suffix(".sig").read_text(encoding="ascii")}

    def test_signed_matched_comparison_promotes_only_current_link(self):
        event = self.comparison_links("positive")
        envelope = self.signed_comparison(event, "1")
        self.assertEqual(self.cli("query", "--level", "E4")["events"], [])
        tampered = envelope | {"signed": envelope["signed"] | {"plan": "d" * 64}}
        self.assertIn("does not match", self.cli("contrast-accept", data=tampered, ok=False))
        accepted = self.cli("contrast-accept", data=envelope)
        self.assertEqual((accepted["effect"], accepted["mean_favorable_difference"], accepted["pairs"]), ("positive", "2", 2))
        self.assertEqual([row["id"] for row in self.cli("query", "--level", "E4")["events"]], [event])
        self.assertEqual(self.cli("report", "--level", "E4")["outcomes"]["positive"], 1)
        chain = self.cli("chain", "controlled-action", "--level", "E4")["chain"]
        self.assertEqual(chain["outcomes"][0]["contrast"]["plan"], envelope["signed"]["plan"])
        measurement = self.project / "matched/speed-pair-first-candidate/artifacts/metrics.json"
        measurement.write_text('{"metric":"elapsed-controlled","unit":"seconds","value":"9"}', encoding="utf-8")
        self.assertEqual(self.cli("query", "--level", "E4")["events"], [])
        self.assertEqual(self.cli("query", "--level", "E3")["events"][0]["id"], event)
        self.cli("contrast-revoke", "speed-pair")
        self.assertIn("revoked", self.cli("contrast-accept", data=envelope, ok=False))

    def assert_outcome_counts(self, effect):
        counts = dict.fromkeys(("positive", "negative", "none", "unknown", "unverified"), 0)
        counts[effect] = 1
        for filters in ((), ("--level", "E4")):
            report = self.cli("report", *filters)
            self.assertEqual(report["outcomes"], counts)
            [todo] = [module for module in report["modules"] if module["module"] == "todo"]
            self.assertEqual(todo["outcomes"], counts)

    def assert_reported_comparison(self, declared_effect, measured_effect):
        self.assert_outcome_counts(measured_effect)
        [attribution] = [row for row in self.cli("export", "--level", "E4", jsonl=True) if row["type"] == "attribution"]
        self.assertEqual(attribution["level"], 4)
        self.assertEqual(attribution["declared_effect"], declared_effect)
        self.assertEqual(attribution["effect"], measured_effect)
        self.assertEqual(attribution["contrast"]["effect"], measured_effect)

    def test_signed_regression_overrides_positive_declaration(self):
        envelope = self.signed_comparison(self.comparison_links("positive"), "5")
        self.assertEqual(self.cli("contrast-accept", data=envelope)["effect"], "negative")
        self.assert_reported_comparison("positive", "negative")

    def test_signed_gain_resolves_unknown_declaration(self):
        envelope = self.signed_comparison(self.comparison_links("unknown"), "1")
        self.assertEqual(self.cli("contrast-accept", data=envelope)["effect"], "positive")
        self.assert_reported_comparison("unknown", "positive")

    def test_conflicting_signed_effects_count_once_as_unknown(self):
        event = self.comparison_links("positive", ("primary", "corrective", "enabling"))
        gain = self.signed_comparison(event, "1")
        loss = self.signed_comparison(event, "5", contrast="regression-pair", role="corrective")
        self.assertEqual(self.cli("contrast-accept", data=gain)["effect"], "positive")
        self.assertEqual(self.cli("contrast-accept", data=loss)["effect"], "negative")
        self.assert_outcome_counts("unknown")
        exported = self.cli("export", "--level", "E4", jsonl=True)
        self.assertCountEqual(
            [(row["id"], row["role"], row["level"], row["effect"], row["declared_effect"], row["contrast"]["effect"])
             for row in exported if row["type"] == "attribution"],
            [("controlled-action", "primary", 4, "positive", "positive", "positive"),
             ("controlled-action", "corrective", 4, "negative", "positive", "negative")],
        )
        self.cli("contrast-revoke", gain["id"])
        self.assert_reported_comparison("positive", "negative")

    def test_pruning_requires_archive_and_retains_idempotency(self):
        event = self.envelope("archived", "prepared")
        self.cli("ingest", data=[event])
        archive = self.root / "impact.jsonl"
        args = ("prune", "--before", "1767225700", "--archive", str(archive))
        self.assertEqual(self.cli(*args), {"archived": 1, "pruned": 1})
        rows = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[1]["id"], "archived")
        self.assertEqual(self.cli("ingest", data=[event]), {"inserted": 0, "duplicates": 1})
        self.assertEqual(self.cli("query")["events"], [])
        self.cli(*args, ok=False)


if __name__ == "__main__":
    unittest.main()

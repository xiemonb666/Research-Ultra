import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from run import RunError, execute, exclusive_lease, gpu_lease, sha256, verify_receipt


class RunContract(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "runs"
        self.git("init", "-q")
        (self.repo / "source.txt").write_text("source\n", encoding="utf-8")
        blob = self.git("hash-object", "-w", "--", "source.txt")
        tree = self.git("mktree", stdin=f"100644 blob {blob}\tsource.txt\n")
        commit = self.git("-c", "user.name=Local Audit", "-c", "user.email=audit@example.invalid",
                          "-c", "commit.gpgsign=false", "commit-tree", tree, stdin="fixture\n")
        self.git("update-ref", "HEAD", commit)
        self.git("read-tree", commit)

    def git(self, *args, stdin=None):
        result = subprocess.run(["git", "-C", str(self.repo), *args], input=stdin.encode() if stdin else None,
                                capture_output=True, timeout=6, check=True)
        return result.stdout.decode().strip()

    def run_with(self, ident, code, *, artifacts=(), timeout=5):
        args = Namespace(workspace=self.repo, out=self.out, id=ident, seed=11, timeout=timeout, input=["source.txt"],
                         artifact=artifacts, gpu=None, command=["--", sys.executable, "-c", code])
        return execute(args)

    def test_snapshot_and_live_profile_share_the_gpu_exclusion(self):
        live = self.root / "omp" / "agent" / "research-ultra"
        live.mkdir(parents=True)
        snapshot = self.root / "versions" / "0.2.0" / "assets" / "agent" / "research-ultra"
        snapshot.mkdir(parents=True)
        (snapshot.parents[2] / "integrity.json").write_text("{}", encoding="ascii")
        uuid = "gpu-00000000-0000-0000-0000-000000000001"
        other = self.root / "other" / "assets" / "agent"
        other.mkdir(parents=True)
        with patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root)):
            with patch("run.__file__", str(live / "run.py")), gpu_lease(uuid, 0):
                with patch("run.__file__", str(snapshot / "run.py")):
                    with self.assertRaisesRegex(RunError, "lease is busy"), gpu_lease(uuid, 0):
                        self.fail("overlapping admission to the same device")
                with patch("run.__file__", str(other / "run.py")):
                    with self.assertRaisesRegex(RunError, "lease is busy"), gpu_lease(uuid, 7):
                        self.fail("physical GPU reappeared at a new index while still leased")
            with exclusive_lease(live / "leases", "gpu-0.sqlite"), patch("run.__file__", str(snapshot / "run.py")):
                with self.assertRaisesRegex(RunError, "lease is busy"), gpu_lease(uuid, 0):
                    self.fail("the new runner bypassed the legacy index reservation")
            with patch("run.__file__", str(snapshot / "run.py")), gpu_lease(uuid, 0):
                self.assertTrue((live / "leases/gpu-0.sqlite").is_file())

    def test_receipt_confirms_argv_artifacts_and_no_provider_env(self):
        source = ("import os,pathlib; assert 'PIXEL_API_KEY' not in os.environ; "
                  "assert os.environ['CUDA_VISIBLE_DEVICES']==''; "
                  "pathlib.Path('result 演.json').write_text(os.environ['OMP_RESEARCH_SEED']); print('done')")
        with patch.dict(os.environ, {"PIXEL_API_KEY": "not-a-credential-test-fixture"}):
            observed = self.run_with("ok", source, artifacts=["result 演.json"])
        self.assertEqual(observed["status"], "succeeded")
        folder = self.out / "ok"
        artifact = folder / "artifacts" / "result 演.json"
        self.assertEqual(artifact.read_text(), "11")
        self.assertEqual(observed["artifacts"][artifact.name]["sha256"], sha256(artifact))
        self.assertEqual(observed["stdout_sha256"], sha256(folder / "stdout.log"))
        prior = (folder / "result.json").read_bytes()
        (self.repo / artifact.name).unlink()
        with self.assertRaises(FileExistsError):
            self.run_with("ok", "raise SystemExit(7)")
        self.assertEqual((folder / "result.json").read_bytes(), prior)

    def test_verify_distinguishes_missing_legacy_and_mutated_receipts(self):
        code = ("from pathlib import Path; assert not Path('answers.json').exists(); "
                "Path('answers.json').write_text('fixed evidence')")
        observed = self.run_with("reopen", code, artifacts=["answers.json"])
        folder = self.out / "reopen"
        self.assertEqual(observed["spec_sha256"], sha256(folder / "spec.json"))
        check = [sys.executable, "-B", str(Path(__file__).with_name("run.py")), "verify", str(folder)]
        receipt = subprocess.run(check, capture_output=True, text=True, timeout=5, check=True)
        self.assertEqual(json.loads(receipt.stdout),
                         {"id": "reopen", "status": "verified", "integrity_verified": True, "checked_artifacts": 1})
        result_path, spec_path = folder / "result.json", folder / "spec.json"
        result_bytes, spec_bytes = result_path.read_bytes(), spec_path.read_bytes()
        result_path.unlink()
        self.assertEqual(verify_receipt(folder), {"status": "incomplete_receipt", "integrity_verified": False})
        legacy = {key: value for key, value in observed.items() if key != "spec_sha256"}
        result_path.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertEqual(verify_receipt(folder)["status"], "legacy_unsealed")
        self.assertFalse(verify_receipt(folder)["integrity_verified"])
        result_path.write_bytes(result_bytes)
        spec_path.write_bytes(spec_bytes + b"\n")
        with self.assertRaisesRegex(RunError, "spec fingerprint mismatch"):
            verify_receipt(folder)
        spec_path.write_bytes(spec_bytes)
        # Same length; JSON or size-only validation would accept the altered bytes.
        (folder / "artifacts" / "answers.json").write_text("fixed Evidence", encoding="utf-8")
        rejected = subprocess.run(check, capture_output=True, text=True, timeout=5)
        self.assertEqual(rejected.returncode, 2)
        self.assertFalse(json.loads(rejected.stdout)["integrity_verified"])
        self.assertEqual((self.repo / "answers.json").read_text(), "fixed evidence")

    def test_false_success_and_timeout_are_not_validated_evidence(self):
        failed = self.run_with("failure", "print('METRIC bogus=100'); raise SystemExit(7)")
        timed = self.run_with("timeout", "import time; time.sleep(3)", timeout=1)
        missing = self.run_with("missing", "pass", artifacts=["absent.json"])
        self.assertEqual((failed["status"], failed["exit_code"], timed["status"], missing["status"]),
                         ("failed", 7, "timeout", "invalid_evidence"))
        self.assertEqual(missing["missing_artifacts"], ["absent.json"])
        copied = json.loads((self.out / "failure" / "spec.json").read_bytes())
        self.assertEqual(copied["head"], self.git("rev-parse", "HEAD"))
        self.assertEqual(verify_receipt(self.out / "timeout")["status"], "run_not_successful")

    def test_mutation_is_detected_and_dirty_checkout_refused(self):
        mutate = "from pathlib import Path; Path('source.txt').write_text('different')"
        observed = self.run_with("mutation", mutate)
        self.assertEqual((observed["status"], observed["checkout_changed"], observed["changed_inputs"]),
                         ("invalid_evidence", True, ["source.txt"]))
        with self.assertRaisesRegex(RunError, "starts dirty"):
            self.run_with("not-run", "pass")
        self.assertFalse((self.out / "not-run").exists())


if __name__ == "__main__":
    unittest.main()

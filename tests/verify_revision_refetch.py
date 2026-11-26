"""Run the paired revision/read-vs-recall check against the frozen 0.1.5 ZIP, with no prompt."""

import argparse
import hashlib
import json
import os
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ARCHIVE_SHA256 = "b8eb58dd048f34ee61f367f0f8234526e4b91696e829952e2d657ad48c01e7b7"
ARMS = ("native", "recall")
EXPECTED = {"affected": ("correct_a_sample_claim", ["-1", "-2"]),
            "unaffected": ("retain_a_sample_claim", ["1", "2"])}


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def emit(path, value):
    path.write_bytes((json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"))


def manifest(cwd, name, dependencies, root):
    emit(cwd / name, {"schema": 3, "reserveTokens": 64, "maxPacketBytes": 8192,
                      "evidence": {key: {"file": key + ".json", "lines": [1, 1],
                                         "sha256": sha(cwd / (key + ".json")), "requires": requires}
                                   for key, requires in dependencies.items()},
                      "packets": {"review": [root]}, "views": {"review": {"required": "review"}}})


def evaluate(records):
    by_kind = {r["kind"]: r for r in records}
    if "binding" not in by_kind:
        return "recover_binding", None
    bq, basis, amendment, binding = (by_kind[k] for k in ("transform", "basis", "amendment", "binding"))
    assert len(by_kind) == len(records) == 4 and binding["amendment"] == amendment["id"]
    assert bq["id"] == basis["transform"] and binding["target"] in ("rank-a@1", "rank-b@1")
    rows = basis["rows"]
    first_row = next(iter(rows))
    assert amendment["row"] == first_row
    x = amendment["replacement"] if binding["target"] == basis["id"] else rows[first_row]
    first_y = [str(sum(coefficient * Fraction(value, bq["denominator"])
                       for coefficient, value in zip(x, column, strict=True)))
               for column in zip(*bq["numerators"], strict=True)]
    return ("correct_a_sample_claim" if any(Fraction(y) < 0 for y in first_y) else "retain_a_sample_claim", first_y)


def run_pair(root, archive):
    if sha(archive) != ARCHIVE_SHA256:
        raise ValueError("run against the frozen Research Ultra 0.1.5 archive")
    source = root / "release"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(source)
    verifier = source / "tests" / "verify_revision_refetch.ts"
    shutil.copyfile(Path(__file__).with_suffix(".ts"), verifier)
    profile, cwd = root / "profile", root / "fixture"
    cwd.mkdir()
    command = [sys.executable, "-B", str(source / "research_ultra.py"), "--root", str(profile)]
    env = {**os.environ, "PIXEL_API_KEY": "research-ultra-check-not-a-credential", "RU_REVISION_ROOT": str(root),
           "OMP_DAEMON_DIR": str(root / "daemon"), "OMP_DAEMON_IDLE_EXIT_GRACE_MS": "100"}
    for key in ("OMP_DAEMON_TCP", "OMP_DAEMON_RESUME"):
        env.pop(key, None)

    def run(args, arm="seed"):
        finished = subprocess.run([*command, *args], env={**env, "RU_REVISION_ARM": arm}, cwd=cwd,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        if finished.returncode != 0:
            raise RuntimeError(finished.stderr.decode(errors="replace"))
        return finished.stdout

    def measure(arm, file, seed=None):
        journal = root / "journals" / arm
        journal.mkdir(parents=True)
        flags = ["-p", "--mode=json", "--no-title", "--no-lsp", "--no-rules", "--no-context-files",
                 "--no-extensions", "-e", str(verifier), "--session-dir", str(journal)]
        if seed is not None:
            copy = journal / seed.name
            shutil.copyfile(seed, copy)
            flags += ["--resume", str(copy)]
        stdout = run(["launch", "--clm-manifest", str(cwd / file), "--", *flags], arm)
        results = [json.loads(line.removeprefix(b"RU_REVISION ")) for line in stdout.splitlines()
                   if line.startswith(b"RU_REVISION ")]
        if len(results) != 1 or results[0].get("ok") is not True or results[0].get("id") != arm:
            raise RuntimeError(f"{arm}: {results or 'missing verifier output'}")
        assert results[0]["preparations"] == 0
        return results[0]

    run(["install"])
    original = [{"kind": "transform", "id": "BQ@1", "numerators": [[5, 10], [11, 2]], "denominator": 5},
                {"kind": "basis", "id": "rank-a@1", "transform": "BQ@1", "rows": {"s1": [1, 0], "s2": [0, 1]}}]
    for file, record in zip(("matrix.json", "basis.json"), original, strict=True):
        emit(cwd / file, record)
    manifest(cwd, "v1.json", {"matrix": [], "basis": ["matrix"]}, "basis")
    first = measure("seed", "v1.json")
    assert first["initialManifest"] == sha(cwd / "v1.json")
    seed = Path((root / "locator").read_text(encoding="utf-8"))
    assert seed.is_file() and seed.parent == root / "journals" / "seed"

    def fingerprints(paths):
        return {file: (sha(file), file.stat().st_mtime_ns) for file in paths}

    # A published correction is a new immutable receipt, not a rewrite of v1 or its journal.
    start = fingerprints([*cwd.glob("*.json"), seed])
    amendment = {"kind": "amendment", "id": "signed-row@2", "row": "s1", "replacement": [-1, 0]}
    emit(cwd / "amendment.json", amendment)
    binding_base = {"kind": "binding", "id": "signed-row-binding@2", "amendment": amendment["id"]}
    for case, target in (("affected", "rank-a@1"), ("unaffected", "rank-b@1")):
        emit(cwd / (case + ".json"), {**binding_base, "target": target})
        manifest(cwd, case + "-v2.json", {"matrix": [], "basis": ["matrix"], "amendment": [],
                                        case: ["basis", "amendment"]}, case)
    released = fingerprints(cwd.glob("*.json"))
    measurements = {}
    masked = []
    for i, (case, expected) in enumerate(EXPECTED.items()):
        outputs = {}
        filename = case + "-v2.json"
        for arm in ARMS[::1 if i == 0 else -1]:
            out = measure(f"{case}-{arm}", filename, seed)
            outputs[arm] = out
            current = [*original, amendment, json.loads((cwd / (case + ".json")).read_bytes())]
            assert out["records"] == current and evaluate(out["records"]) == expected
            assert out["implicit"] == ("unknown_view" if arm == "recall" else None)
            assert out["manifest"] == (sha(cwd / filename) if arm == "recall" else None)
        assert outputs["recall"]["records"] == outputs["native"]["records"]
        hidden = [r for r in outputs["native"]["records"] if r["kind"] != "binding"]
        assert evaluate(hidden) == ("recover_binding", None)
        masked.append(hidden)
        measurements[case] = {"expectedAction": expected[0], "firstLabel": expected[1], "arms": outputs}
    assert masked[0] == masked[1]
    assert fingerprints(start) == start and fingerprints(released) == released
    all_arms = [r for m in measurements.values() for r in m["arms"].values()]
    assert len({r["checkpoint"] for r in all_arms}) == len({r["before"] for r in all_arms}) == 1
    assert all(r["retainedItems"] > 0 for r in all_arms)
    return {"scope": "Windows OMP 19.2.0 native prepared replay; deterministic oracle, no model",
            "archiveSha256": ARCHIVE_SHA256, "cases": measurements, "maskedCasesIndistinguishable": True,
            "frozenInputsWithUnchangedHashesAndMtimes": len(released) + 1, "providerPreparations": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    scratch = Path(tempfile.mkdtemp(prefix="RU revision pair ")).resolve()
    try:
        proof = run_pair(scratch, args.archive.resolve(strict=True))
    finally:
        try:
            shutil.rmtree(scratch)
        except PermissionError:
            time.sleep(0.75)
            shutil.rmtree(scratch)
    print(json.dumps(proof))

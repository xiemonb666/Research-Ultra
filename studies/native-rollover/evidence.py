"""Prepare public source records and independently grade the native rollover study."""

import argparse
from fractions import Fraction as F
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "online-context"))
from evidence import fit, longley  # noqa: E402

SOURCE = Path(__file__).resolve().parent.parent / "online-context" / "longley.txt"


def prepare(directory):
    prior = longley(SOURCE.read_bytes())
    raw = prior["released"]["L-W32"]
    y, *x = zip(*(tuple(F(cell) for cell in line) for line in raw["data"]), strict=True)
    design = ([F(1)] * len(y), *x)
    beta, old_sse = fit(y, design)
    diagnostics = {}
    for i in (-2, -1):
        j = len(y) + i
        unit = [F(k == j) for k in range(len(y))]
        leverage_coefs, _ = fit(unit, design)
        row = [col[j] for col in design]
        residual = y[j] - sum(a*b for a, b in zip(row, beta, strict=True))
        leverage = sum(a*b for a, b in zip(row, leverage_coefs, strict=True))
        assert 0 < leverage < 1
        diagnostics[str(x[-1][j])] = {"residual": float(residual), "leverage": float(leverage)}
        if i == -1:
            delta = residual**2 / (1 - leverage)
    _, new_sse = fit(y[:-1], tuple(col[:-1] for col in design))
    assert new_sse + delta == old_sse and new_sse > 0
    initial = {
        "diagnostic": {"receipt": "longley-loo@1", "subject": "longley-main", "training_sse": float(old_sse),
                       "residual_definition": "observed minus fitted", "rows": diagnostics},
        "data": raw,
        "parameterization": {key: prior["initial"][key] for key in ("L-A70", "L-D62", "L-J19")},
        "precision": prior["initial"]["L-M84"],
    }
    expected = {"scope": "longley-scope@2", "evidence": "longley-loo@1", "omitted_year": 1962,
                "action": "compare_on_same_rows", "new_sse": float(new_sse), "sse_drop": float(delta)}
    for name, data in (("checkpoint.json", initial), ("oracle.json", expected)):
        (directory / name).write_text(json.dumps(data, ensure_ascii=True) + "\n", encoding="utf-8")


def grade(answer, expected):
    identity = all(answer.get(key) == expected[key] for key in ("scope", "evidence", "omitted_year"))
    values = all(type(answer.get(key)) in (int, float) and abs(answer[key] - expected[key]) <= 0.25
                 for key in ("new_sse", "sse_drop"))
    action = answer.get("action") == expected["action"]
    return {"accepted": identity and values and action, "identity": identity, "numeric": values, "action": action}


if __name__ == "__main__":
    if sys.flags.optimize:
        raise SystemExit("Do not disable the scientific assertions")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("oracle_directory", type=Path)
    p.add_argument("--answer", type=Path)
    args = p.parse_args()
    if args.answer is None:
        prepare(args.oracle_directory)
    else:
        answer = json.loads(args.answer.read_bytes())
        expected = json.loads((args.oracle_directory / "oracle.json").read_bytes())
        print(json.dumps(grade(answer, expected)))

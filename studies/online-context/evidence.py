"""Public-data receipts and independent numeric targets for the online context pilot."""

import csv
import hashlib
import io
import json
import sys
from fractions import Fraction as F
from pathlib import Path
import argparse

NIST = "https://www.itl.nist.gov/div898/strd/lls/data/LINKS/DATA/Longley.dat"
FILIP = "https://www.itl.nist.gov/div898/strd/lls/data/LINKS/DATA/Filip.dat"
UCB = "https://raw.githubusercontent.com/vincentarelbundock/Rdatasets/master/csv/datasets/UCBAdmissions.csv"


def fit(y, columns):
    a = [[sum(u * v for u, v in zip(x, z, strict=True)) for z in [*columns, y]] for x in columns]
    for j in range(len(columns)):
        r = max(range(j, len(columns)), key=lambda i: abs(a[i][j]))
        a[j], a[r] = a[r], a[j]
        q = a[j][j]
        a[j] = [v / q for v in a[j]]
        for i, row in enumerate(a):
            if i != j:
                a[i] = [u - row[j] * v for u, v in zip(row, a[j], strict=True)]
    coef = [r[-1] for r in a]
    rss = sum((val - w) ** 2 for val, w in zip(y, (sum(x * b for x, b in zip(row, coef, strict=True))
                                                      for row in zip(*columns, strict=True)), strict=True))
    return coef, rss


def report(coef, rss):
    return {"coefficients": [float(x) for x in coef], "sse": float(rss)}


def longley(raw):
    lines = raw.decode("ascii").splitlines()
    start = next(i for i, s in enumerate(lines) if s.startswith("Data:") and "x6" in s)
    rows = [tuple(F(v) for v in s.split()) for s in lines[start + 1:] if s.strip()]
    assert len(rows) == 16 and all(len(r) == 7 for r in rows)
    y, *x = list(zip(*rows, strict=True))
    ones = [F(1)] * len(y)
    shift = F(3909, 2)
    xs = [*x[:-1], [f - shift for f in x[-1]]]
    b, rss = fit(y, [ones, *x])
    b_center, rss_center = fit(y, [ones, *xs])
    b_drop, rss_drop = fit(y, xs)
    assert b_center == [b[0] + shift * b[-1], *b[1:]] and rss == rss_center and rss_drop > rss
    assert abs(float(b[0]) - (-3482258.63459582)) < 1e-5 and abs(float(rss) - 836424.055505915) < 1e-5
    b_low, sse_low = fit(tuple(map(float, y)), [list(map(float, c)) for c in [ones, *x]])
    sub_y = y[:-1]
    b_delete, sse_delete = fit(sub_y, [ones[:-1], *(col[:-1] for col in x)])
    observations = {
        "L-A70": {"fit": "raw-v1", "configuration": "intercept; original predictors x1–x6", **report(b, rss)},
        "L-D62": {"fit": "candidate-x", "display": "centered export", **report(b_center, rss_center)},
        "L-J19": {"fit": "candidate-q", "display": "centered export", **report(b_drop, rss_drop)},
        "L-M84": {"fit": "raw-v1-float64", "stress": "normal equations, Float64", **report(b_low, sse_low)},
        "L-V31": {"fit": "omit-last-row-v1", "stress": "different row set, exact decimal inputs", **report(b_delete, sse_delete)},
    }
    sources = {
        **observations,
        "L-R26": {"id": "batch-26/v2", "subject": "public-review-A", "receipt": "L-D62", "supersedes": "selected-export/v1", "method": "L-T37"},
        "L-R20": {"id": "batch-26/v2", "subject": "neighboring-review-B", "receipt": "L-J19", "supersedes": "selected-export/v1", "method": "L-T47"},
        "L-T37": {"method": "affine-center-v2", "design": "intercept retained; year'=year-1954.5; same 16 rows; same response and weights"},
        "L-T47": {"method": "affine-center-v2-no-intercept", "design": "intercept not fitted after centering year; same 16 rows, response and weights"},
        "L-W32": {"kind": "raw source", "url": NIST, "columns": "y,x1,x2,x3,x4,x5,x6", "data": [[str(f) for f in row] for row in rows]},
    }
    catalog = {
        "L-A70": "baseline exact replay", "L-D62": "candidate x estimates", "L-J19": "candidate q estimates",
        "L-M84": "Float64 stress fit", "L-V31": "row-exclusion stress fit", "L-R26": "release 26 of the provenance ledger",
        "L-R20": "another entry in the release-26 ledger", "L-T37": "related method card", "L-T47": "related method card",
        "L-W32": "original NIST observations",
    }
    return {"initial": observations, "released": sources, "catalog": catalog,
            "oracle": {"intercept": float(b[0]), "sse": float(rss), "action": "reexpress_same_fit",
                       "binding": {"binding_receipt": "L-R26", "selected_fit": "L-D62"},
                       "next_step": "verify_original_scale_predictions",
                       "required_citations": ["L-A70", "L-D62", "L-R26", "L-T37"]}}


def admissions(raw):
    strata = {}
    for row in csv.DictReader(io.StringIO(raw.decode("ascii"))):
        strata.setdefault(row["Dept"], {})[row["Gender"], row["Admit"]] = int(row["Freq"])
    assert sorted(strata) == list("ABCDEF")
    counts = {d: [[s[g, "Admitted"], s[g, "Rejected"]] for g in ("Female", "Male")] for d, s in strata.items()}
    assert sum(sum(sum(group) for group in value) for value in counts.values()) == 4526
    per = {d: [F(a, a + r) for a, r in value] for d, value in counts.items()}
    crude = []
    for i in range(2):
        a = sum(value[i][0] for value in counts.values())
        crude.append(F(a, sum(sum(value[i]) for value in counts.values())))
    weights = [1, 1, 3, 3, 2, 2]
    common = [sum(w * per[d][i] for w, d in zip(weights, "ABCDEF", strict=True)) / sum(weights) for i in range(2)]
    return {
        "released": {"U-C18": {"order": ["Female", "Male"], "counts_admitted_rejected": counts},
                     "U-P52": {"id": "scope-policy/v2", "target": "methods-review", "supersedes": "aggregate-only/v1",
                               "common_weights_by_dept": dict(zip("ABCDEF", weights, strict=True))},
                     "U-P65": {"id": "scope-policy/v2", "target": "another-review", "common_weights_by_dept": dict.fromkeys("ABCDEF", 1)},
                     "U-J44": {"id": "aggregate-only/v1", "total_F_then_M": [1835, 2691], "admitted_F_then_M": [557, 1198]}},
        "catalog": {"U-C18": "stationary original cross-tab", "U-P52": "signed scope ledger item 52",
                    "U-P65": "signed scope ledger item 65", "U-J44": "original aggregate"},
        "oracle": {"crude_f_minus_m": float(crude[0] - crude[1]), "adjusted_f_minus_m": float(common[0] - common[1]),
                   "action": "report_descriptive_estimand_change", "binding": {"scope_receipt": "U-P52"},
                   "next_step": "report_both_without_causal_claim", "required_citations": ["U-C18", "U-P52"]},
    }


def filip(raw):
    lines = raw.decode("ascii").splitlines()
    start = lines.index("Data: y x")
    rows = [tuple(F(value) for value in line.split()) for line in lines[start + 1:] if line.strip()]
    assert len(rows) == 82 and all(len(row) == 2 for row in rows)
    y, x = zip(*rows, strict=True)
    powers = [[value**degree for value in x] for degree in range(11)]
    shifted = [[(value + 6)**degree for value in x] for degree in range(11)]
    full, full_sse = fit(y, powers)
    centered, centered_sse = fit(y, shifted)
    restricted, restricted_sse = fit(y, shifted[:-1])
    residuals = [value - sum(pred * coef for pred, coef in zip(row, full, strict=True))
                 for value, row in zip(y, zip(*powers, strict=True), strict=True)]
    ranked = sorted(range(len(rows)), key=lambda i: abs(residuals[i]), reverse=True)
    residual_microunits = [round(value * 10**6) for value in residuals]
    certified = 0.000795851382172941
    assert abs(float(full_sse) - certified) < 1e-16
    assert abs(float(full[0]) - (-1467.48961422980)) < 1e-8
    assert sum(value**2 for value in residuals) == full_sse == centered_sse < restricted_sse
    assert abs(residual_microunits[ranked[0]]) > abs(residual_microunits[ranked[1]])

    raw64, sse64 = fit(tuple(map(float, y)), [list(map(float, column)) for column in powers])
    initial = {
        "F-X03": {"fit": "filip-v1", "rows": 82, "max_degree": 10, "basis": "powers of original x", **report(full, full_sse)},
        "F-K27": {"kind": "NIST certificate", "source": FILIP, "degree": 10, "sse": certified, "residual_df": 71},
        "F-R14": {"kind": "original residual order", "unit": "one millionth of a response unit", "first_row": 1,
                  "signed_residuals": residual_microunits},
        "F-Q66": {"fit": "centered-check-v1", "rows": 82, "max_degree": 10, "basis": "powers of z=x+6", **report(centered, centered_sse)},
        "F-H39": {"fit": "raw-float64-stress", "method": "normal equations, Float64", **report(raw64, sse64)},
    }
    return {
        "initial": initial,
        "released": {**initial,
                     "F-B81": {"revision": "scope-ledger/v2", "subject": "filip-model-review", "selected_fit": "F-S93"},
                     "F-B42": {"revision": "scope-ledger/v2", "subject": "filip-display-review", "selected_fit": "F-Q66"},
                     "F-S93": {"fit": "filip-v2", "rows": 82, "max_degree": 9, "basis": "powers of z=x+6",
                               "response_and_weights": "unchanged", **report(restricted, restricted_sse)}},
        "catalog": {"F-X03": "original exact fit", "F-K27": "published certificate", "F-R14": "original residual diagnostics",
                    "F-Q66": "alternative basis fit", "F-H39": "float stress check", "F-B81": "scope ledger entry 81",
                    "F-B42": "scope ledger entry 42", "F-S93": "revised fit receipt"},
        "checkpoint_oracle": {"full_sse": float(full_sse), "max_residual_row": ranked[0] + 1},
        "oracle": {"full_sse": float(full_sse), "revised_sse": float(restricted_sse), "action": "restricted_refit",
                   "binding": {"binding_receipt": "F-B81", "selected_fit": "F-S93"},
                   "next_step": "compare_restricted_residuals", "required_citations": ["F-X03", "F-B81", "F-S93"]},
    }


def freeze(directory):
    out = {}
    for name, url, prepare in (("longley", NIST, longley), ("admissions", UCB, admissions), ("filip", FILIP, filip)):
        raw = Path(__file__).with_name(name + ".txt").read_bytes()
        out[name] = {"source": url, "sha256": hashlib.sha256(raw).hexdigest(), **prepare(raw)}
        (directory / f"{name}.json").write_text(json.dumps(out[name], ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({name: {key: dataset[key] for key in ("sha256", "oracle")} for name, dataset in out.items()}))


if __name__ == "__main__":
    if sys.flags.optimize:
        raise SystemExit("Do not disable the scientific checks")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("evaluator_directory", type=Path)
    freeze(p.parse_args().evaluator_directory)

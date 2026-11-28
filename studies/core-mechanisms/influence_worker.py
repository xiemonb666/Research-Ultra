"""Trusted CPU worker for a model-proposed, exact nested OLS influence audit."""

from collections import Counter
from fractions import Fraction
import json
from operator import add, mul, sub, truediv
from pathlib import Path
import sys

NAMES = ("e0", "e1", "h0", "h1")
OPERATORS = {"+": add, "-": sub, "*": mul, "/": truediv}
STABLE = ["-", ["*", "e0", "e0"], ["*", "e1", "e1"]]


def compile_score(expression):
    remaining = 21

    def node(value):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError("ranking expression exceeds 21 nodes")
        if type(value) is int and value in (0, 1):
            constant = Fraction(value)
            return lambda _: constant
        if isinstance(value, str) and value in NAMES:
            index = NAMES.index(value)
            return lambda row: row[index]
        if isinstance(value, list) and len(value) == 3 and isinstance(value[0], str) and value[0] in OPERATORS:
            operation, left, right = OPERATORS[value[0]], node(value[1]), node(value[2])
            return lambda row: operation(left(row), right(row))
        raise ValueError("invalid ranking expression")

    return node(expression)


def fit(points, degree):
    response = tuple(y for y, _ in points)
    basis = []
    for power in range(degree + 1):
        column = [x**power for _, x in points]
        for prior, norm, _ in basis:
            scale = sum(a*b for a, b in zip(column, prior, strict=True)) / norm
            column = [a - scale*b for a, b in zip(column, prior, strict=True)]
        norm = sum(x*x for x in column)
        projection = sum(a*b for a, b in zip(response, column, strict=True)) / norm
        basis.append((column, norm, projection))
    residuals = [y - sum(column[i]*projection for column, _, projection in basis) for i, y in enumerate(response)]
    leverage = [sum(column[i]**2/norm for column, norm, _ in basis) for i in range(len(points))]
    return sum(e*e for e in residuals), residuals, leverage


def audit(rows, recipe):
    if set(recipe) != {"expr", "kernel"} or recipe["kernel"] not in ("direct", "leverage"):
        raise ValueError("invalid paired audit recipe")
    score = compile_score(recipe["expr"])
    if not 0 < len(rows) <= 128 or any(type(row[0]) is not int or row[0] < 1 for row in rows) or len({row[0] for row in rows}) != len(rows):
        raise ValueError("require 1–128 distinct positive row IDs")
    points = [(Fraction(y), Fraction(x)) for _, y, x in rows]
    counts = Counter(x for _, x in points)
    eligible = [i for i, (_, x) in enumerate(points) if len(points) - 1 >= 4 and len(counts) - (counts[x] == 1) >= 3]
    if not eligible:
        return {"row": None, "factorizations": 0}
    factorizations = 0

    def decompose(sample, degree):
        nonlocal factorizations
        factorizations += 1
        return fit(sample, degree)

    s0, e0, h0 = decompose(points, 1)
    s1, e1, h1 = decompose(points, 2)
    if any(not (0 <= h0[i] < 1 and 0 <= h1[i] < 1) for i in eligible):
        raise ArithmeticError("post-deletion rank guard disagrees with exact leverage")
    chosen = max(eligible, key=lambda i: (score((e0[i], e1[i], h0[i], h1[i])), -rows[i][0]))
    if recipe["kernel"] == "leverage":
        deleted = (s0 - e0[chosen]**2/(1-h0[chosen]), s1 - e1[chosen]**2/(1-h1[chosen]))
    else:
        retained = points[:chosen] + points[chosen+1:]
        deleted = tuple(decompose(retained, degree)[0] for degree in (1, 2))
    return {"row": rows[chosen][0], "full": [str(s0), str(s1)], "deleted": list(map(str, deleted)), "factorizations": factorizations}


if __name__ == "__main__":
    inputs, recipe, output = map(Path, sys.argv[1:])
    result = audit(json.loads(inputs.read_bytes()), json.loads(recipe.read_bytes()))
    with output.open("x", encoding="ascii") as stream:
        json.dump(result, stream, separators=(",", ":"))

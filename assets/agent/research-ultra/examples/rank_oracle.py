"""Exact CPU oracle: rank-one shared linear trunk versus two independent heads."""

import argparse
from fractions import Fraction
from math import isqrt


def losses(condition):
    # Four unit-basis samples with equal weights, averaged across two tasks:
    # MSE = ||M-B||_F²/4. Rank one incurs the smaller eigenvalue of BᵀB divided by 4.
    sign = 1 if condition == "collinear" else -1
    target = ((2, 1), (2, sign))
    left, right = zip(*target, strict=True)
    a = sum(x * x for x in left)
    b = sum(x * y for x, y in zip(left, right, strict=True))
    d = sum(y * y for y in right)
    disc = (a - d) ** 2 + 4 * b ** 2
    root = isqrt(disc)
    if root * root != disc:
        raise ArithmeticError("fixture no longer admits an exact rational rank-one loss")
    return Fraction(a + d - root, 8), Fraction(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--condition", required=True, choices=("collinear", "independent"))
    args = parser.parse_args()
    shared, independent = losses(args.condition)
    print("METRIC sample_count=4")
    print(f"METRIC shared_rank1_mse={float(shared):g}")
    print(f"METRIC independent_mse={float(independent):g}")
    print(f"ASI condition={args.condition}")


if __name__ == "__main__":
    main()

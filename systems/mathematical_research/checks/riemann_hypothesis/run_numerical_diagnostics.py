"""Run every promoted high-precision RH diagnostic."""

from __future__ import annotations

import platform

import mpmath

from theta_numerical_diagnostics import (
    run_finite_hankel,
    run_pf5_interval_reproduction,
    run_theta_normalization,
)


def main() -> None:
    print(f"python={platform.python_version()}")
    print(f"mpmath={mpmath.__version__}")
    run_theta_normalization()
    print()
    run_finite_hankel()
    print()
    run_pf5_interval_reproduction()
    print("\nNumerical suite complete. No all-order or RH conclusion is licensed.")


if __name__ == "__main__":
    main()

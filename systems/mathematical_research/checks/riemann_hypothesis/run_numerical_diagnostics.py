"""Run every promoted high-precision RH diagnostic."""

from __future__ import annotations

import platform
import sys
from pathlib import Path

import mpmath
import numpy

CHECKS_ROOT = Path(__file__).resolve().parent
if str(CHECKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CHECKS_ROOT))

import check_weyl_volterra_bridge_numerical
import check_curvature_candidate_numerical
import diagnose_c104_q3_semilocal
from theta_numerical_diagnostics import (
    run_bernstein_pick_candidate_diagnostic,
    run_finite_hankel,
    run_pf5_interval_reproduction,
    run_theta_normalization,
)


def main() -> None:
    print(f"python={platform.python_version()}")
    print(f"mpmath={mpmath.__version__}")
    print(f"numpy={numpy.__version__}")
    run_theta_normalization()
    print()
    run_finite_hankel()
    print()
    run_bernstein_pick_candidate_diagnostic()
    print()
    run_pf5_interval_reproduction()
    print()
    check_weyl_volterra_bridge_numerical.main()
    print()
    check_curvature_candidate_numerical.main()
    print()
    diagnose_c104_q3_semilocal.main()
    print("\nNumerical suite complete. No all-order or RH conclusion is licensed.")


if __name__ == "__main__":
    main()

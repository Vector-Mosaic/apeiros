"""Non-rigorous finite-window diagnostics for the C-104 Q=3 defect.

The calculation replaces the true half-line Fourier/Sonin projection by an
odd periodic logarithmic grid, then selects numerical singular modes whose
pair-of-projections eigenvalues are close to one.  It searches a legal common-
bump triple-zero subspace for the smallest approximate value of

    W_{infinity,2}(G) - Tr(V_2(G) Pi_2 V_2(G)^*).

The odd grid avoids the unpaired Nyquist mode.  Stability across windows is a
candidate-selection diagnostic only.  No output is an interval enclosure, a
counterexample, a finite-to-infinite inference, Weil positivity, or RH proof.
"""

from __future__ import annotations

import math

import mpmath as mp
import numpy as np


def require(condition: bool, message: str) -> None:
    """Fail on numerical-health regressions, not on mathematical truth."""

    if not condition:
        raise RuntimeError(message)


def smooth_bump(x: np.ndarray, epsilon: float) -> np.ndarray:
    """Return the standard compact C-infinity bump on (-epsilon, epsilon)."""

    scaled = x / epsilon
    answer = np.zeros_like(x)
    mask = np.abs(scaled) < 1
    answer[mask] = np.exp(-1 / (1 - scaled[mask] ** 2))
    return answer


def archimedean_fourier_phase(frequencies: np.ndarray) -> np.ndarray:
    """Evaluate exp(2 i theta(s)) in the primary-source convention."""

    mp.mp.dps = 40
    values: list[complex] = []
    for frequency in frequencies:
        s = mp.mpf(float(frequency))
        z = mp.mpf("0.25") + 0.5j * s
        phase = mp.power(mp.pi, -1j * s) * mp.gamma(z) / mp.gamma(mp.conj(z))
        values.append(complex(phase))
    return np.asarray(values)


def approximate_semilocal_trace_weight(
    size: int,
    half_window: float,
    sonin_threshold: float,
) -> tuple[np.ndarray, np.ndarray, float, float, int]:
    """Build the periodic pair-of-projections approximation and p=2 range."""

    require(size % 2 == 1, "the diagnostic requires an odd grid")
    spacing = 2 * half_window / size
    log_coordinate = -half_window + spacing * np.arange(size)
    frequencies = 2 * np.pi * np.fft.fftfreq(size, d=spacing)
    discrete_fourier = np.fft.fft(np.eye(size), axis=0, norm="ortho")
    phase = archimedean_fourier_phase(frequencies)
    convolution = discrete_fourier.conj().T @ (phase[:, None] * discrete_fourier)
    inversion = np.eye(size)[(-np.arange(size)) % size]
    physical_fourier = inversion @ convolution

    unitary_error = float(
        np.linalg.norm(physical_fourier.conj().T @ physical_fourier - np.eye(size))
    )
    involution_error = float(np.linalg.norm(physical_fourier @ physical_fourier - np.eye(size)))

    positive = np.flatnonzero(log_coordinate >= 0)
    corner = physical_fourier[np.ix_(positive, positive)]
    eigenvalues, eigenvectors = np.linalg.eigh(corner.conj().T @ corner)
    keep = eigenvalues >= sonin_threshold
    arch_basis = np.zeros((size, int(np.sum(keep))), dtype=complex)
    arch_basis[positive, :] = eigenvectors[:, keep]

    ell = math.log(2)
    local_factor = 1 - 2 ** -0.5 * np.exp(-1j * ell * frequencies)
    arch_spectral = discrete_fourier @ arch_basis
    semilocal_physical = discrete_fourier.conj().T @ (
        local_factor[:, None] * arch_spectral
    )
    semilocal_basis, _ = np.linalg.qr(semilocal_physical, mode="reduced")
    semilocal_spectral = discrete_fourier @ semilocal_basis
    trace_weight = np.sum(np.abs(semilocal_spectral) ** 2, axis=1)
    return frequencies, trace_weight, unitary_error, involution_error, arch_basis.shape[1]


def search_common_bump_family(
    size: int,
    half_window: float,
    epsilon: float = 0.035,
    sonin_threshold: float = 0.999999999,
) -> tuple[float, float, float, float, int]:
    """Return the smallest defect in an approximate 17-bump periodic model."""

    spacing = 2 * half_window / size
    coordinate = -half_window + spacing * np.arange(size)
    frequencies, trace_weight, unitary_error, involution_error, rank = (
        approximate_semilocal_trace_weight(size, half_window, sonin_threshold)
    )

    half_horizon = 0.5 * math.log(3)
    centers = np.linspace(-half_horizon + 1.1 * epsilon, half_horizon - 1.1 * epsilon, 17)
    bump_transform = spacing * np.fft.fft(smooth_bump(coordinate, epsilon))
    features = bump_transform[:, None] * np.exp(
        -1j * frequencies[:, None] * centers[None, :]
    )

    ell = math.log(2)
    r = 2 ** -0.5
    mp.mp.dps = 40
    weil_weight = np.asarray(
        [
            float(mp.re(mp.digamma(mp.mpf("0.25") + 0.5j * float(s))))
            - math.log(math.pi)
            - 2 * r * ell * math.cos(ell * float(s))
            for s in frequencies
        ]
    )
    spectral_measure = 1 / (size * spacing)
    weil_matrix = np.real(
        spectral_measure * (features.conj().T @ (weil_weight[:, None] * features))
    )
    trace_matrix = np.real(features.conj().T @ (trace_weight[:, None] * features))
    norm_matrix = np.real(spectral_measure * (features.conj().T @ features))

    constraints = np.vstack(
        (np.exp(-centers / 2), np.ones_like(centers), np.exp(centers / 2))
    )
    _, _, right_singular = np.linalg.svd(constraints)
    null_basis = right_singular[3:].T
    defect = null_basis.T @ (weil_matrix - trace_matrix) @ null_basis
    norm = null_basis.T @ norm_matrix @ null_basis
    norm_values, norm_vectors = np.linalg.eigh(norm)
    inverse_root = (
        norm_vectors @ np.diag(norm_values ** -0.5) @ norm_vectors.conj().T
    )
    normalized_defect = inverse_root @ defect @ inverse_root
    values, vectors = np.linalg.eigh((normalized_defect + normalized_defect.T) / 2)
    coefficients = null_basis @ inverse_root @ vectors[:, 0]
    constraint_residual = float(np.linalg.norm(constraints @ coefficients))
    return (
        float(values[0]),
        constraint_residual,
        unitary_error,
        involution_error,
        rank,
    )


def main() -> None:
    results: list[float] = []
    for size, half_window in ((511, 10.0), (767, 12.0), (1023, 14.0)):
        defect, residual, unitary, involution, rank = search_common_bump_family(
            size, half_window
        )
        print(
            f"N={size} L={half_window:.1f} rank={rank} "
            f"min_defect_per_norm={defect:.12e} "
            f"constraint_residual={residual:.3e} "
            f"unitary_error={unitary:.3e} involution_error={involution:.3e}"
        )
        require(unitary < 1e-10, "periodic Fourier model lost unitarity")
        require(involution < 1e-10, "odd-grid Fourier model lost involutivity")
        require(residual < 1e-10, "triple-zero numerical constraint drifted")
        results.append(defect)

    require(max(results) < -0.03, "the stored negative diagnostic is not stable")
    print(
        "DIAGNOSTIC ONLY: repeated negative finite-model values require true "
        "Sonin/prolate and inverse-compression tail bounds before promotion."
    )


if __name__ == "__main__":
    main()

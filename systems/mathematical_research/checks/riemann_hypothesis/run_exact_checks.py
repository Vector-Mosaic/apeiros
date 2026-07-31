"""Run every promoted exact finite RH audit check under one interpreter."""

from __future__ import annotations

import platform
import sys
from pathlib import Path

import flint
import sympy

CHECKS_ROOT = Path(__file__).resolve().parent
if str(CHECKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CHECKS_ROOT))

import check_audit_extensions
import check_native_campaign_001
import check_native_campaign_002
import check_native_campaign_003
import check_native_campaign_004
import check_native_campaign_005
import check_native_campaign_006
import check_native_campaign_007
import check_native_campaign_008
import check_native_campaign_009
import check_native_campaign_010
import check_native_campaign_011
import check_native_campaign_012
import check_native_campaign_013
import check_native_campaign_014
import check_native_campaign_015
import check_native_campaign_016
import check_native_campaign_017
import check_native_campaign_018
import check_native_campaign_019
import check_native_campaign_020
import check_n1k1_sorted_orientation_group
import check_post_c66_range_refinement
import check_post_c89_strategic_synthesis
import check_c90_mellin_loewner_obstruction
import check_c91_weil_localization
import check_c92_weil_schur_obstruction
import check_c93_suzuki_flow_obstruction
import check_c94_suzuki_ground_regular
import check_c95_suzuki_ground_cluster
import check_c96_odd_prime_continuum
import check_c97_cumulative_screw
import check_c98_prime_power_reserve
import check_post_c98_strategic_synthesis
import check_post_c105_strategic_synthesis
import check_post_c106_weighted_swap_discriminator
import check_post_c107_orthogonal_source_synthesis
import check_post_c107_affine_heat_rigidity
import check_post_c108_nonaffine_heat_discriminators
import check_post_c109_orthogonal_target_formation
import check_post_c110_weyl_shift_discriminator
import check_post_c111_suzuki_tail_selection
import check_post_c112_compensated_half_parameter
import check_post_c114_strategic_synthesis
import check_post_c115_source_acquisition
import check_post_c116_target_formation
import check_post_c119_strategic_synthesis
import check_post_c120_metric_target_formation
import check_post_c121_strategic_synthesis
import check_post_c122_coefficient_critical_wedge
import check_post_c123_nuttall_tail_source
import check_post_c126_jp_certificate
import check_post_c127_fifth_order_boundary
import check_post_c128_sixth_order_dominance
import check_post_c129_sixth_order_boundary
import check_post_c130_seventh_order_dominance
import check_post_c131_seventh_order_boundary
import check_post_c132_eighth_order_transition
import check_post_c133_second_tail_synthesis
import check_post_c134_second_tail_global
import check_post_c135_eighth_order_boundary
import check_post_c136_order_nine_discriminator
import check_post_c137_third_tail_discriminator
import check_post_c138_fourth_tail_global
import check_post_c139_ninth_order_boundary
import check_post_c139_ninth_order_boundary_independent
import check_post_c140_order_raising_synthesis
import check_post_c141_mixed_tail_boundary
import check_post_c142_michalowski_gate_a
import check_post_c143_michalowski_gate_b
import check_post_c144_michalowski_gate_c
import check_post_c145_critical_cone_synthesis
import check_post_c146_diagonal_tail_order_ten
import check_post_c147_joint_saddle_target
import check_post_c148_reserve_ensemble
import check_post_c150_collision_profile
import check_post_c151_confluence_stability
import check_post_c152_all_center_crowding
import check_post_c153_orbital_reduction
import check_post_c154_paired_radial
import check_post_c155_global_cancellation
import check_post_c157_theta_source_acquisition
import check_post_c158_cyclic_heat_discriminator
import check_post_c159_two_particle_discriminator
import check_c99_lee_yang_candidate_formation
import check_c100_jensen_backstep_obstruction
import check_c103_brownian_semilocal_synthesis
import check_c104_q3_semilocal_projection
import check_c105_q3_certificate_framework
import check_c22_limit_first_refinement
import check_c22_cross_index_refinement
import check_coefficient_source_induction_refinement
import check_augmented_dyadic_state_refinement
import check_boundary_cocycle_tensor_refinement
import check_color_level_intertwiner_refinement
import check_orientation_current_refinement
import check_c77_feature_composition_refinement
import check_c78_transport_obstruction
import check_c79_unbounded_form_domain
import check_c80_tikhonov_regularization
import check_c81_two_scale_matrix_refinement
import check_c82_second_feature_refinement
import check_c85_gamma_boundary_refinement
import check_c87_corrected_intertwiner_refinement
import check_c89_boundary_order_refinement
import check_post_campaign_017_refinement
import check_post_campaign_017_spectral_refinement
import check_c49_certificate_refinement
import check_c50_cross_ray_refinement
import check_c51_hardy_dyadic_refinement
import check_c54_composition_refinement
import check_odd_jacobi_reflection_refinement
import check_component_lift_refinement
import check_anisotropic_allocation_refinement
import check_green_boundary_refinement
import check_curvature_candidate_refinement
import check_two_source_intertwiner_refinement
import check_symbolic_identities
import check_weyl_volterra_bridge


def main() -> None:
    print(f"python={platform.python_version()}")
    print(f"sympy={sympy.__version__}")
    print(f"python-flint={flint.__version__}")
    check_symbolic_identities.main()
    check_audit_extensions.main()
    check_native_campaign_001.main()
    check_native_campaign_002.main()
    check_native_campaign_003.main()
    check_native_campaign_004.main()
    check_native_campaign_005.main()
    check_native_campaign_006.main()
    check_native_campaign_007.main()
    check_native_campaign_008.main()
    check_native_campaign_009.main()
    check_native_campaign_010.main()
    check_native_campaign_011.main()
    check_native_campaign_012.main()
    check_native_campaign_013.main()
    check_native_campaign_014.main()
    check_native_campaign_015.main()
    check_native_campaign_016.main()
    check_native_campaign_017.main()
    check_native_campaign_018.main()
    check_native_campaign_019.main()
    check_native_campaign_020.main()
    check_n1k1_sorted_orientation_group.main()
    check_post_c66_range_refinement.main()
    check_c22_limit_first_refinement.main()
    check_c22_cross_index_refinement.main()
    check_coefficient_source_induction_refinement.main()
    check_augmented_dyadic_state_refinement.main()
    check_color_level_intertwiner_refinement.main()
    check_boundary_cocycle_tensor_refinement.main()
    check_orientation_current_refinement.main()
    check_c77_feature_composition_refinement.main()
    check_c78_transport_obstruction.main()
    check_c79_unbounded_form_domain.main()
    check_c80_tikhonov_regularization.main()
    check_c81_two_scale_matrix_refinement.main()
    check_c82_second_feature_refinement.main()
    check_c85_gamma_boundary_refinement.main()
    check_c87_corrected_intertwiner_refinement.main()
    check_c89_boundary_order_refinement.main()
    check_post_c89_strategic_synthesis.main()
    check_c90_mellin_loewner_obstruction.main()
    check_c91_weil_localization.main()
    check_c92_weil_schur_obstruction.main()
    check_c93_suzuki_flow_obstruction.main()
    check_c94_suzuki_ground_regular.main()
    check_c95_suzuki_ground_cluster.main()
    check_c96_odd_prime_continuum.main()
    check_c97_cumulative_screw.main()
    check_c98_prime_power_reserve.main()
    check_post_c98_strategic_synthesis.main()
    check_c99_lee_yang_candidate_formation.main()
    check_c100_jensen_backstep_obstruction.main()
    check_c103_brownian_semilocal_synthesis.main()
    check_c104_q3_semilocal_projection.main()
    check_c105_q3_certificate_framework.main()
    check_post_c105_strategic_synthesis.main()
    check_post_c106_weighted_swap_discriminator.main()
    check_post_c107_orthogonal_source_synthesis.main()
    check_post_c107_affine_heat_rigidity.main()
    check_post_c108_nonaffine_heat_discriminators.main()
    check_post_c109_orthogonal_target_formation.main()
    check_post_c110_weyl_shift_discriminator.main()
    check_post_c111_suzuki_tail_selection.main()
    check_post_c112_compensated_half_parameter.main()
    check_post_c114_strategic_synthesis.main()
    check_post_c115_source_acquisition.main()
    check_post_c116_target_formation.main()
    check_post_c119_strategic_synthesis.main()
    check_post_c120_metric_target_formation.main()
    check_post_c121_strategic_synthesis.main()
    check_post_c122_coefficient_critical_wedge.main()
    check_post_c123_nuttall_tail_source.main()
    check_post_c126_jp_certificate.main()
    check_post_c127_fifth_order_boundary.main()
    check_post_c128_sixth_order_dominance.main()
    check_post_c129_sixth_order_boundary.main()
    check_post_c130_seventh_order_dominance.main()
    check_post_c131_seventh_order_boundary.main()
    check_post_c132_eighth_order_transition.main()
    check_post_c133_second_tail_synthesis.main()
    check_post_c134_second_tail_global.main()
    check_post_c135_eighth_order_boundary.main()
    check_post_c136_order_nine_discriminator.main()
    check_post_c137_third_tail_discriminator.main()
    check_post_c138_fourth_tail_global.main()
    check_post_c139_ninth_order_boundary.main()
    check_post_c139_ninth_order_boundary_independent.main()
    check_post_c140_order_raising_synthesis.main()
    check_post_c141_mixed_tail_boundary.main()
    check_post_c142_michalowski_gate_a.main()
    check_post_c143_michalowski_gate_b.main()
    check_post_c144_michalowski_gate_c.main()
    check_post_c145_critical_cone_synthesis.main()
    check_post_c146_diagonal_tail_order_ten.main()
    check_post_c147_joint_saddle_target.main()
    check_post_c148_reserve_ensemble.main()
    check_post_c150_collision_profile.main()
    check_post_c151_confluence_stability.main()
    check_post_c152_all_center_crowding.main()
    check_post_c153_orbital_reduction.main()
    check_post_c154_paired_radial.main()
    check_post_c155_global_cancellation.main()
    check_post_c157_theta_source_acquisition.main()
    check_post_c158_cyclic_heat_discriminator.main()
    check_post_c159_two_particle_discriminator.main()
    check_post_campaign_017_refinement.main()
    check_post_campaign_017_spectral_refinement.main()
    check_weyl_volterra_bridge.main()
    check_c49_certificate_refinement.main()
    check_c50_cross_ray_refinement.main()
    check_c51_hardy_dyadic_refinement.main()
    check_c54_composition_refinement.main()
    check_odd_jacobi_reflection_refinement.main()
    check_component_lift_refinement.main()
    check_anisotropic_allocation_refinement.main()
    check_green_boundary_refinement.main()
    check_curvature_candidate_refinement.main()
    check_two_source_intertwiner_refinement.main()
    print("\nExact suite complete. No all-order or RH conclusion is licensed.")


if __name__ == "__main__":
    main()

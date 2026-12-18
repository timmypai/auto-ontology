"""Run all offline suites and reject missing, empty or skipped coverage."""
from pathlib import Path
import sys
import unittest

REQUIRED = {
    'test_adapter_diagnostics.Local.test_collection_or_mask_failure_withholds_all_logs',
    'test_adapter_diagnostics.Local.test_first_runs_have_distinct_secrets',
    'test_adapter_diagnostics.Local.test_lifecycle_preserves_private_credentials_and_volume',
    'test_adapter_diagnostics.Local.test_no_reseed_or_unsafe_env',
    'test_adapter_diagnostics.Local.test_rejects_wrong_image_revision_host_and_published_database',
    'test_adapter_diagnostics.Local.test_timeout_names_frontend_url_and_safe_events',
    'test_ao_ci.Evidence.test_cleanup_error_withholds_evidence',
    'test_ao_ci.Evidence.test_evidence_retains_live_observation_and_red_exit',
    'test_ao_ci.Evidence.test_failed_service_cannot_prove_import',
    'test_ao_ci.Evidence.test_failure_retains_observed_service_exit',
    'test_ao_ci.Evidence.test_incomplete_positive_proof_is_red',
    'test_ao_ci.Evidence.test_logs_contain_no_free_text',
    'test_ao_ci.Evidence.test_mask_failure_still_cleans_up_and_withholds',
    'test_ao_ci.Evidence.test_meaningless_or_private_events_withheld',
    'test_ao_ci.Evidence.test_only_negative_push_selects_assertion',
    'test_ao_ci.Evidence.test_partial_live_state_cannot_prove_injected_failure',
    'test_ao_ci.Evidence.test_setup_failure_cannot_prove_post_import_assertion',
    'test_ao_ci.Evidence.test_stale_publication_is_not_reused',
    'test_ao_ci.Evidence.test_unchecked_fields_stay_private',
    'test_ao_ci.Evidence.test_wrong_identity_and_original_exit_withheld',
    'test_ao_release.Package.test_collision_and_failed_deploy_do_not_roll_back',
    'test_ao_release.Package.test_deterministic_committed_files_only',
    'test_ao_release.Package.test_invalid_inputs_never_reach_docker',
    'test_ao_release.Package.test_status_requires_actual_running_release_and_private_database',
    'test_ao_release.Package.test_symlinks_and_overwrites_rejected',
    'test_ao_verify.Acceptance.test_cleanup_only_removes_owned_volume_and_tag',
    'test_ao_verify.Acceptance.test_live_identity_and_contents_must_survive_both_cycles',
    'test_ao_verify.Acceptance.test_local_playwright_pair_skips_install_and_checks_version',
    'test_ao_verify.Acceptance.test_partial_start_cleanup_and_collision',
    'test_install_contract.InstallationContract.test_compose_pins_release_and_keeps_database_private',
    'test_install_contract.InstallationContract.test_example_contains_no_usable_credentials_or_remote_database',
    'test_install_contract.InstallationContract.test_image_preserves_upstream_and_does_not_copy_private_files',
    'test_offline.Discovery.test_discovery_rejects_missing_empty_failed_and_skipped',
    'test_offline.Discovery.test_required_identities_present',
}


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def covered(directory, tests):
    ids = {case.id() for case in tests}
    modules = {case.__class__.__module__ for case in tests}
    return (REQUIRED <= ids and len(ids) == len(tests)
            and all(p.stem in modules for p in directory.glob('test*.py'))
            and all(not getattr(case.__class__, '__unittest_skip__', False)
                    and not getattr(getattr(case, case._testMethodName), '__unittest_skip__', False)
                    for case in tests))


def check(directory):
    suite = unittest.defaultTestLoader.discover(str(directory))
    tests = list(cases(suite))
    if not covered(directory, tests):
        print('Missing required offline coverage', file=sys.stderr); return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful() or bool(result.skipped or result.expectedFailures) or result.testsRun != len(tests))


if __name__ == '__main__':
    sys.exit(check(Path(__file__).resolve().parents[1] / 'tests'))

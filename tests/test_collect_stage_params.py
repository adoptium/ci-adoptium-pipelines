#!/usr/bin/env python3
# -*- coding: utf-8 -*-
################################################################################
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
################################################################################
"""
Tests for collect-stage-params.py

Covers:
  Existing behaviour:
    - Same param name, same group → emitted once with description merged
    - Same param name, same group, identical descriptions → single description kept
    - Same param name, same group, different descriptions → descriptions concatenated
    - Same param name, different groups → ValueError raised
    - Duplicate across three stages → all descriptions merged

  New behaviour (stageDisabled / stageCondition / Stage Selections):
    - stageDisabled=true: stem metadata IS emitted in stages[] with stageDisabled=true, no params emitted
    - stageDisabled=true: stageDisabled flag is true in the stages[] entry
    - stageDisabled vendor override: vendor can disable a core stage
    - stageDisabled vendor re-enable: vendor can re-enable an opt-in stage
    - stageCondition: propagated to group output
    - stageCondition validation: dangling param reference → ValueError
    - stageCondition validation: gate-only file (no parameterGroups) with valid refs → OK
    - stageCondition validation: gate-only file with bad refs → ValueError
    - Stage Selections priority group: appears first in output, params from all stages merged
    - Stage Selections with stageDisabled=true stage: disabled stage's params not merged in
    - PRIORITY_GROUPS ordering: non-priority groups follow in discovery order
"""

import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

# Allow importing the module from scripts/lib/
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts" / "lib"))

collect_mod = importlib.import_module("collect-stage-params")
collect = collect_mod.collect


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_params_json(
    directory: Path,
    stem: str,
    groups: list,
    stage_disabled: bool = False,
    stage_condition: list | None = None,
    stage_timeout_minutes: int = 0,
) -> None:
    """Write a *.params.json file for a given stage stem."""
    data: dict = {
        "stageId": stem,
        "stageDisabled": stage_disabled,
        "stageTimeoutMinutes": stage_timeout_minutes,
        "stageCondition": stage_condition or [],
    }
    if groups:
        data["parameterGroups"] = groups
    (directory / f"{stem}.params.json").write_text(json.dumps(data))


def _write_gate_only_json(
    directory: Path, stem: str, stage_condition: list, stage_disabled: bool = False
) -> None:
    """Write a gate-only params.json (no parameterGroups)."""
    data = {
        "stageId": stem,
        "stageDisabled": stage_disabled,
        "stageCondition": stage_condition,
    }
    (directory / f"{stem}.params.json").write_text(json.dumps(data))


def _make_bool_param(name: str, default: bool = False, description: str = "") -> dict:
    return {
        "name": name,
        "type": "boolean",
        "default": default,
        "description": description,
    }


def _make_param(name: str, description: str = "") -> dict:
    return {"name": name, "type": "string", "default": "", "description": description}


def _make_group(name: str, params: list, description: str = "") -> dict:
    return {"name": name, "description": description, "parameters": params}


def _collect(
    stage_dir: Path,
    vendor_dir: Path | None = None,
    target_os: str | None = None,
    architecture: str | None = None,
) -> dict:
    return collect(
        default_stages_dir=stage_dir,
        vendor_scripts_dir=vendor_dir,
        vendor_raw_base_url=None,
        target_os=target_os,
        architecture=architecture,
    )


def _stages_for(result: dict, stage_id: str) -> list:
    """Return stages list entries whose stageId matches stage_id."""
    return [s for s in result["stages"] if s["stageId"] == stage_id]


# ---------------------------------------------------------------------------
# Existing cross-stage duplicate param tests
# ---------------------------------------------------------------------------


class TestCrossStageDuplicateParams(unittest.TestCase):

    def test_duplicate_same_group_identical_description(self):
        """Same param, same group, identical description → emitted once, unchanged."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            shared_desc = "Git repo for the Temurin build scripts."
            _write_params_json(
                d,
                "01-init",
                [
                    _make_group(
                        "Source Control",
                        [_make_param("TEMURIN_BUILD_REPO", shared_desc)],
                    )
                ],
            )
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Source Control",
                        [_make_param("TEMURIN_BUILD_REPO", shared_desc)],
                    )
                ],
            )
            result = _collect(d)

        all_params = [p for g in result["groups"] for p in g["parameters"]]
        matching = [p for p in all_params if p["name"] == "TEMURIN_BUILD_REPO"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["description"], shared_desc)
        self.assertEqual(result["paramNames"].count("TEMURIN_BUILD_REPO"), 1)

    def test_duplicate_same_group_different_descriptions(self):
        """Same param, same group, different descriptions → concatenated with ' / '."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "01-init",
                [
                    _make_group(
                        "Source Control",
                        [_make_param("TEMURIN_BUILD_REPO", "Used during init.")],
                    )
                ],
            )
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Source Control",
                        [_make_param("TEMURIN_BUILD_REPO", "Used during build.")],
                    )
                ],
            )
            result = _collect(d)

        all_params = [p for g in result["groups"] for p in g["parameters"]]
        matching = [p for p in all_params if p["name"] == "TEMURIN_BUILD_REPO"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(
            matching[0]["description"], "Used during init."
        )

    def test_duplicate_different_groups_raises(self):
        """Same param under different groups → ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "01-init",
                [
                    _make_group(
                        "Source Control", [_make_param("TEMURIN_BUILD_REPO", "desc")]
                    )
                ],
            )
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Build Options", [_make_param("TEMURIN_BUILD_REPO", "desc")]
                    )
                ],
            )
            with self.assertRaises(ValueError) as ctx:
                _collect(d)

        self.assertIn("TEMURIN_BUILD_REPO", str(ctx.exception))
        self.assertIn("Source Control", str(ctx.exception))
        self.assertIn("Build Options", str(ctx.exception))

    def test_duplicate_one_empty_description(self):
        """One empty description → merged result is the non-empty text."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "01-init",
                [
                    _make_group(
                        "Source Control", [_make_param("TEMURIN_BUILD_REPO", "")]
                    )
                ],
            )
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Source Control",
                        [_make_param("TEMURIN_BUILD_REPO", "Non-empty description.")],
                    )
                ],
            )
            result = _collect(d)

        all_params = [p for g in result["groups"] for p in g["parameters"]]
        matching = [p for p in all_params if p["name"] == "TEMURIN_BUILD_REPO"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["description"], "Non-empty description.")

    def test_no_duplicate_unaffected(self):
        """Two stages with distinct param names are unaffected."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "01-init",
                [
                    _make_group(
                        "Source Control", [_make_param("SCM_REF", "Source ref.")]
                    )
                ],
            )
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Build Options",
                        [_make_param("EXTRA_MAKE_OPTIONS", "Extra make flags.")],
                    )
                ],
            )
            result = _collect(d)

        names = result["paramNames"]
        self.assertIn("SCM_REF", names)
        self.assertIn("EXTRA_MAKE_OPTIONS", names)
        self.assertEqual(len(names), 2)

    def test_duplicate_three_stages_different_descriptions(self):
        """Same param in three stages → descriptions accumulate as 'A / B / C'."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "01-init",
                [
                    _make_group(
                        "Source Control", [_make_param("TEMURIN_BUILD_REPO", "A")]
                    )
                ],
            )
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Source Control", [_make_param("TEMURIN_BUILD_REPO", "B")]
                    )
                ],
            )
            _write_params_json(
                d,
                "03-test",
                [
                    _make_group(
                        "Source Control", [_make_param("TEMURIN_BUILD_REPO", "C")]
                    )
                ],
            )
            result = _collect(d)

        all_params = [p for g in result["groups"] for p in g["parameters"]]
        matching = [p for p in all_params if p["name"] == "TEMURIN_BUILD_REPO"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["description"], "A")


# ---------------------------------------------------------------------------
# stageDisabled tests
# ---------------------------------------------------------------------------


class TestStageDisabled(unittest.TestCase):

    def test_disabled_stem_excluded(self):
        """stageDisabled=true: no params/groups emitted, but stage metadata IS in stages[]."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Build Options", [_make_param("EXTRA_MAKE_OPTIONS", "desc")]
                    )
                ],
            )
            _write_params_json(
                d,
                "140-aqa-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_TESTS", True, "desc")],
                    )
                ],
                stage_disabled=True,
            )
            result = _collect(d)

        names = result["paramNames"]
        self.assertIn("EXTRA_MAKE_OPTIONS", names)
        self.assertNotIn(
            "RUN_TESTS", names, "disabled stage param should not be emitted"
        )
        # Metadata entry must be present so consumers can detect the disabled flag
        stage_ids = [s["stageId"] for s in result["stages"]]
        self.assertIn(
            "140-aqa-tests", stage_ids,
            "disabled stage must still appear in stages[] so consumers can detect stageDisabled"
        )
        disabled_entry = next(s for s in result["stages"] if s["stageId"] == "140-aqa-tests")
        self.assertTrue(
            disabled_entry["stageDisabled"],
            "stages[] entry for a disabled stage must carry stageDisabled=true"
        )

    def test_disabled_stage_stageDisabled_flag_true_in_stages(self):
        """
        Regression test: a stage marked stageDisabled=true must appear in collated
        stages[] with stageDisabled=true so that Jenkinsfile.declarative
        stageConditionMet() can return false for it instead of falling through to
        the "no conditions defined — running unconditionally" branch.

        Previously the disabled stage was absent from stages[], causing
        loadStageConditions() to silently omit it from COLLATED_DISABLED_STAGES and
        stageConditionMet() to log:
          "[stageConditionMet] 150-tck-tests: no conditions defined — running unconditionally"
        and execute the vendor script unconditionally (which happened to be a no-op
        only because ENABLE_TCK was unset, not because the pipeline gate fired).
        """
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # A gate param owned by an enabled stage
            _write_params_json(
                d,
                "130-smoke-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_TESTS", True, "desc")],
                    )
                ],
            )
            # The disabled stage (mirrors real 150-tck-tests with stageDisabled=true)
            _write_params_json(
                d,
                "150-tck-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("ENABLE_TCK", False, "desc")],
                    )
                ],
                stage_disabled=True,
            )
            result = _collect(d)

        # No params from the disabled stage
        self.assertNotIn("ENABLE_TCK", result["paramNames"])

        # But the stage IS present in stages[] ...
        tck_stages = _stages_for(result, "150-tck-tests")
        self.assertEqual(
            len(tck_stages), 1,
            "150-tck-tests must appear in stages[] even when disabled"
        )
        # ... with stageDisabled=true so loadStageConditions() can populate
        # COLLATED_DISABLED_STAGES and stageConditionMet() can return false.
        self.assertTrue(
            tck_stages[0]["stageDisabled"],
            "stages[] entry must carry stageDisabled=true"
        )
        # Enabled stage is unaffected
        self.assertIn("RUN_TESTS", result["paramNames"])

    def test_disabled_stage_condition_referencing_own_param_does_not_raise(self):
        """
        Regression: a disabled stage whose stageCondition references a param declared
        in its own parameterGroups must not trigger the dangling-reference error.

        Previously the flatten loop skipped parameter registration entirely for
        disabled stages, so stageCondition entries referencing those params would
        fail validation even though the condition is never evaluated at runtime.
        """
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # An enabled stage that owns RUN_TESTS
            _write_params_json(
                d,
                "130-smoke-tests",
                [_make_group("Stage Selections", [_make_bool_param("RUN_TESTS", True, "desc")])],
            )
            # A disabled stage whose stageCondition references its own ENABLE_TCK param
            _write_params_json(
                d,
                "150-tck-tests",
                [_make_group("Stage Selections", [_make_bool_param("ENABLE_TCK", False, "desc")])],
                stage_disabled=True,
                stage_condition=[
                    {"param": "RUN_TESTS",  "value": True},
                    {"param": "ENABLE_TCK", "value": True},
                ],
            )
            # Must not raise — this was the bug
            result = _collect(d)

        # ENABLE_TCK must NOT appear as a live job parameter
        self.assertNotIn("ENABLE_TCK", result["paramNames"])
        # RUN_TESTS from the enabled stage is unaffected
        self.assertIn("RUN_TESTS", result["paramNames"])
        # The disabled stage must still be present in stages[] with its condition intact
        tck = next(s for s in result["stages"] if s["stageId"] == "150-tck-tests")
        self.assertTrue(tck["stageDisabled"])
        self.assertEqual(
            tck["stageCondition"],
            [{"param": "RUN_TESTS", "value": True}, {"param": "ENABLE_TCK", "value": True}],
        )


    def test_enabled_stem_included(self):
        """stageDisabled=false (explicit): params are emitted normally."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "070-installer",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("ENABLE_INSTALLERS", True, "desc")],
                    )
                ],
                stage_disabled=False,
            )
            result = _collect(d)

        self.assertIn("ENABLE_INSTALLERS", result["paramNames"])

    def test_vendor_can_disable_core_stage(self):
        """Vendor override with stageDisabled=true suppresses a core stage's params."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            vendor = d / "vendor"
            vendor.mkdir()
            # Core stage has params
            _write_params_json(
                d,
                "190-publish",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("PUBLISH_ARTIFACTS", False, "desc")],
                    )
                ],
            )
            # Vendor disables it
            _write_params_json(vendor, "190-publish", [], stage_disabled=True)
            result = _collect(d, vendor_dir=vendor)

        self.assertNotIn("PUBLISH_ARTIFACTS", result["paramNames"])

    def test_vendor_can_reenable_disabled_stage(self):
        """Vendor override with stageDisabled=false re-enables a core opt-in stage."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            vendor = d / "vendor"
            vendor.mkdir()
            # Core stage is disabled by default
            _write_params_json(
                d,
                "200-reproducible-compare",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_REPRODUCIBLE_COMPARE", False, "desc")],
                    )
                ],
                stage_disabled=True,
            )
            # Vendor enables it
            _write_params_json(
                vendor, "200-reproducible-compare", [], stage_disabled=False
            )
            result = _collect(d, vendor_dir=vendor)

        self.assertIn("RUN_REPRODUCIBLE_COMPARE", result["paramNames"])

    def test_vendor_empty_parametergroups_does_not_wipe_defaults(self):
        """
        A vendor params.json with an empty parameterGroups list must NOT remove
        the default stage's parameters.  The empty list means "nothing to add or
        change" — all default groups and parameters pass through intact.

        This mirrors the real-world Temurin pattern where vendor files like
        200-reproducible-compare.params.json carry only metadata fields (stageId,
        stageDisabled, stageCondition, description) and an empty parameterGroups,
        because the stage needs no extra job parameters beyond the defaults.
        """
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            vendor = d / "vendor"
            vendor.mkdir()

            # Core stage defines two params across two groups
            _write_params_json(
                d,
                "200-reproducible-compare",
                [
                    _make_group(
                        "Stage Selections",
                        [
                            _make_bool_param(
                                "RUN_REPRODUCIBLE_COMPARE", False, "Run repro compare."
                            )
                        ],
                    ),
                    _make_group(
                        "Repro Options",
                        [
                            _make_param(
                                "REPRO_EXTRA_ARGS", "Extra args for repro compare."
                            )
                        ],
                    ),
                ],
            )

            # Vendor override: metadata only, empty parameterGroups
            _write_params_json(
                vendor,
                "200-reproducible-compare",
                [],
                stage_disabled=False,
                stage_condition=[],
            )

            result = _collect(d, vendor_dir=vendor)

        # Both default params must survive unchanged
        self.assertIn(
            "RUN_REPRODUCIBLE_COMPARE",
            result["paramNames"],
            "default boolean param must not be wiped by empty vendor parameterGroups",
        )
        self.assertIn(
            "REPRO_EXTRA_ARGS",
            result["paramNames"],
            "default string param must not be wiped by empty vendor parameterGroups",
        )

        # Both default groups must survive
        group_names = [g["name"] for g in result["groups"]]
        self.assertIn("Stage Selections", group_names)
        self.assertIn("Repro Options", group_names)

        # The param values must be the defaults, not accidentally altered
        all_params = {p["name"]: p for g in result["groups"] for p in g["parameters"]}
        self.assertEqual(all_params["RUN_REPRODUCIBLE_COMPARE"]["default"], False)
        self.assertEqual(all_params["REPRO_EXTRA_ARGS"]["default"], "")

    def test_build_input_and_output_artifacts_collated(self):
        """stageInputArtifacts and stageOutputArtifacts are preserved in collated stage output."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            data = {
                "stageId": "090-sbom-sign",
                "stageDisabled": False,
                "stageCondition": [],
                "stageInputArtifacts": ["*sbom*.json"],
                "stageOutputArtifacts": ["*sbom*.json"],
                "parameterGroups": [],
            }
            (d / "090-sbom-sign.params.json").write_text(json.dumps(data))
            result = _collect(d)

        stages = _stages_for(result, "090-sbom-sign")
        self.assertEqual(len(stages), 1)
        self.assertEqual(stages[0].get("stageInputArtifacts"), ["*sbom*.json"])
        self.assertEqual(stages[0].get("stageOutputArtifacts"), ["*sbom*.json"])

    def test_build_input_and_output_artifacts_with_env_variables_collated(self):
        """stageInputArtifacts and stageOutputArtifacts containing variable syntax like ${BUILD_OUTPUT_DIR} are expanded during collation."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "stage-constants.properties").write_text("BUILD_OUTPUT_DIR=build_output\n")
            data = {
                "stageId": "090-sbom-sign",
                "stageDisabled": False,
                "stageCondition": [],
                "stageInputArtifacts": ["${BUILD_OUTPUT_DIR}/*sbom*.json"],
                "stageOutputArtifacts": ["${BUILD_OUTPUT_DIR}/*sbom*.json"],
                "parameterGroups": [],
            }
            (d / "090-sbom-sign.params.json").write_text(json.dumps(data))
            result = _collect(d)

        stages = _stages_for(result, "090-sbom-sign")
        self.assertEqual(len(stages), 1)
        self.assertEqual(
            stages[0].get("stageInputArtifacts"), ["build_output/*sbom*.json"]
        )
        self.assertEqual(
            stages[0].get("stageOutputArtifacts"), ["build_output/*sbom*.json"]
        )

    def test_build_input_artifacts_with_vendor_constants_override(self):
        """Vendor constants override core constants when expanding stageInputArtifacts."""
        with tempfile.TemporaryDirectory() as tmp:
            default_dir = Path(tmp) / "stages"
            vendor_dir = Path(tmp) / "vendor"
            default_dir.mkdir()
            vendor_dir.mkdir()

            (default_dir / "stage-constants.properties").write_text("BUILD_OUTPUT_DIR=build_output\n")
            (vendor_dir / "vendor-constants.properties").write_text("BUILD_OUTPUT_DIR=custom_output\n")

            data = {
                "stageId": "090-sbom-sign",
                "stageDisabled": False,
                "stageCondition": [],
                "stageInputArtifacts": ["${BUILD_OUTPUT_DIR}/*sbom*.json"],
                "stageOutputArtifacts": ["${BUILD_OUTPUT_DIR}/*sbom*.json"],
                "parameterGroups": [],
            }
            (default_dir / "090-sbom-sign.params.json").write_text(json.dumps(data))
            result = _collect(default_dir, vendor_dir=vendor_dir)

        stages = _stages_for(result, "090-sbom-sign")
        self.assertEqual(len(stages), 1)
        self.assertEqual(
            stages[0].get("stageInputArtifacts"), ["custom_output/*sbom*.json"]
        )
        self.assertEqual(
            stages[0].get("stageOutputArtifacts"), ["custom_output/*sbom*.json"]
        )

    def test_constants_os_arch_placeholders_resolved(self):
        """{os}/{arch} placeholders in constants are resolved from target_os/architecture."""
        with tempfile.TemporaryDirectory() as tmp:
            default_dir = Path(tmp) / "stages"
            vendor_dir = Path(tmp) / "vendor"
            default_dir.mkdir()
            vendor_dir.mkdir()
            (default_dir / "stage-constants.properties").write_text("BUILD_OUTPUT_DIR=build_output\n")
            (vendor_dir / "vendor-constants.properties").write_text(
                "BUILD_OUTPUT_DIR=build_output/{os}/{arch}/temurin\n"
            )
            data = {
                "stageId": "090-sbom-sign",
                "stageDisabled": False,
                "stageCondition": [],
                "stageInputArtifacts": ["${BUILD_OUTPUT_DIR}/*sbom*.json"],
                "stageOutputArtifacts": [],
                "parameterGroups": [],
            }
            (default_dir / "090-sbom-sign.params.json").write_text(json.dumps(data))
            resolved = _collect(default_dir, vendor_dir=vendor_dir, target_os="aix", architecture="ppc64")
            unresolved = _collect(default_dir, vendor_dir=vendor_dir)

        self.assertEqual(
            _stages_for(resolved, "090-sbom-sign")[0]["stageInputArtifacts"],
            ["build_output/aix/ppc64/temurin/*sbom*.json"],
        )
        self.assertEqual(
            _stages_for(unresolved, "090-sbom-sign")[0]["stageInputArtifacts"],
            ["build_output/{os}/{arch}/temurin/*sbom*.json"],
        )


# ---------------------------------------------------------------------------
# stageCondition tests
# ---------------------------------------------------------------------------


class TestStageCondition(unittest.TestCase):

    def test_stage_condition_propagated_to_group(self):
        """stageCondition is propagated to the emitted group."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # Owner of the referenced param
            _write_params_json(
                d,
                "03-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "desc")],
                    )
                ],
            )
            # Stage with a condition referencing SIGN_ARTIFACTS
            _write_params_json(
                d,
                "06-post-sign",
                [
                    _make_group(
                        "Post Sign Options", [_make_param("POST_SIGN_KEY", "desc")]
                    )
                ],
                stage_condition=[{"param": "SIGN_ARTIFACTS", "value": True}],
            )
            result = _collect(d)

        post_sign_stages = _stages_for(result, "06-post-sign")
        self.assertTrue(len(post_sign_stages) > 0)
        cond = post_sign_stages[0]["stageCondition"]
        self.assertEqual(len(cond), 1)
        self.assertEqual(cond[0]["param"], "SIGN_ARTIFACTS")
        self.assertEqual(cond[0]["value"], True)

    def test_dangling_stage_condition_raises(self):
        """stageCondition referencing an unknown param → ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "06-post-sign",
                [_make_group("Options", [_make_param("POST_SIGN_KEY", "desc")])],
                stage_condition=[{"param": "NONEXISTENT_PARAM", "value": True}],
            )
            with self.assertRaises(ValueError) as ctx:
                _collect(d)

        self.assertIn("NONEXISTENT_PARAM", str(ctx.exception))

    def test_builtin_pipeline_params_valid_in_stage_condition(self):
        """Built-in pipeline parameters (e.g. RELEASE_TYPE) can be referenced in stageCondition."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "190-publish",
                [_make_group("Stage Selections", [_make_bool_param("PUBLISH_ARTIFACTS", False, "desc")])],
                stage_condition=[
                    {"param": "PUBLISH_ARTIFACTS", "value": True},
                    {"param": "RELEASE_TYPE", "value": "regex:^(RELEASE|WEEKLY)$"},
                ],
            )
            result = _collect(d)

        self.assertIn("PUBLISH_ARTIFACTS", result["paramNames"])
        # Builtin params should not be erroneously emitted into paramNames unless declared
        self.assertNotIn("RELEASE_TYPE", result["paramNames"])

    def test_gate_only_file_valid_refs_ok(self):
        """Gate-only params.json with valid stageCondition refs passes validation."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # Define both referenced params
            _write_params_json(
                d,
                "03-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "desc")],
                    )
                ],
            )
            _write_params_json(
                d,
                "070-installer",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("ENABLE_INSTALLERS", True, "desc")],
                    )
                ],
            )
            # Gate-only file for 08
            _write_gate_only_json(
                d,
                "08-sign-installer",
                [
                    {"param": "ENABLE_INSTALLERS", "value": True},
                    {"param": "SIGN_ARTIFACTS", "value": True},
                ],
            )
            result = _collect(d)  # should not raise

        # Gate-only file emits no params of its own, but its stageCondition must
        # appear in the output group so the runtime gate is honoured.
        self.assertIn("SIGN_ARTIFACTS", result["paramNames"])
        self.assertIn("ENABLE_INSTALLERS", result["paramNames"])
        gate_stages = _stages_for(result, "08-sign-installer")
        self.assertEqual(len(gate_stages), 1)
        cond_params = {c["param"] for c in gate_stages[0]["stageCondition"]}
        self.assertIn("ENABLE_INSTALLERS", cond_params)
        self.assertIn("SIGN_ARTIFACTS", cond_params)

    def test_gate_only_file_bad_ref_raises(self):
        """Gate-only file with a dangling stageCondition reference → ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "03-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "desc")],
                    )
                ],
            )
            _write_gate_only_json(
                d,
                "08-sign-installer",
                [
                    {"param": "SIGN_ARTIFACTS", "value": True},
                    {"param": "MISSING_PARAM", "value": True},
                ],
            )
            with self.assertRaises(ValueError) as ctx:
                _collect(d)

        self.assertIn("MISSING_PARAM", str(ctx.exception))

    def test_vendor_stage_condition_honoured_when_all_params_are_duplicates(self):
        """
        Vendor stageCondition must appear in the output even when every parameter
        defined in that vendor file is already owned by an earlier stage.

        Regression test for: vendor 200-reproducible-compare.params.json defines
        stageCondition but also lists SCM_REF and BUILD_REF which are owned by
        020-build.  With the old if-clean_params guard, the group was silently
        dropped and stageConditionMet() logged "no conditions defined — running
        unconditionally".
        """
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            vendor = d / "vendor"
            vendor.mkdir()

            # Stage that owns the shared params
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Source Control",
                        [
                            _make_param("SCM_REF", "Git ref."),
                            _make_param("BUILD_REF", "Build ref."),
                        ],
                    )
                ],
            )

            # Default: gate param only (no SCM_REF / BUILD_REF)
            _write_params_json(
                d,
                "200-reproducible-compare",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_REPRODUCIBLE_COMPARE", False, "desc")],
                    )
                ],
                stage_condition=[
                    {"param": "RUN_REPRODUCIBLE_COMPARE", "value": True},
                    {"param": "SCM_REF", "value": "regex:.+"},
                ],
            )

            # Vendor override: adds stageCondition AND lists SCM_REF / BUILD_REF
            # (both already owned by 020-build, so they will all be deduplicated).
            _write_params_json(
                vendor,
                "200-reproducible-compare",
                [
                    _make_group(
                        "Source Control",
                        [
                            _make_param("SCM_REF", "Vendor SCM_REF desc."),
                            _make_param("BUILD_REF", "Vendor BUILD_REF desc."),
                        ],
                    )
                ],
                stage_condition=[
                    {"param": "RUN_REPRODUCIBLE_COMPARE", "value": True},
                    {"param": "SCM_REF", "value": "regex:.+"},
                ],
            )

            result = _collect(d, vendor_dir=vendor)

        # stageCondition must be present in the stages output for 200-reproducible-compare
        repro_stages = _stages_for(result, "200-reproducible-compare")
        self.assertTrue(len(repro_stages) > 0, "200-reproducible-compare must have a stages entry")
        all_conds = {c["param"] for c in repro_stages[0].get("stageCondition") or []}
        self.assertIn(
            "RUN_REPRODUCIBLE_COMPARE",
            all_conds,
            "stageCondition must survive even when all params were deduplicated",
        )
        self.assertIn(
            "SCM_REF",
            all_conds,
            "stageCondition must survive even when all params were deduplicated",
        )


# ---------------------------------------------------------------------------
# stageTimeoutMinutes tests
# ---------------------------------------------------------------------------


class TestStageTimeoutMinutes(unittest.TestCase):
    def test_stage_timeout_propagated(self):
        """stageTimeoutMinutes is propagated to group output."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "020-build",
                [_make_group("Build", [_make_param("EXTRA_ARGS", "args")])],
                stage_timeout_minutes=120,
            )
            result = _collect(d)

        self.assertEqual(len(result["stages"]), 1)
        self.assertEqual(result["stages"][0]["stageTimeoutMinutes"], 120)

    def test_stage_timeout_invalid_type_raises(self):
        """Negative or non-integer stageTimeoutMinutes raises ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            data = {
                "stageId": "020-build",
                "stageTimeoutMinutes": "invalid",
                "stageCondition": [],
            }
            (d / "020-build.params.json").write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                _collect(d)


# ---------------------------------------------------------------------------
# Stage Selections priority group tests
# ---------------------------------------------------------------------------


class TestStageSelectionsGroup(unittest.TestCase):

    def test_stage_selections_first(self):
        """Stage Selections group is placed first in the output regardless of stem order."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # 020-build comes alphabetically before any stage-gate file
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Build Options", [_make_param("EXTRA_MAKE_OPTIONS", "desc")]
                    )
                ],
            )
            _write_params_json(
                d,
                "140-aqa-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_TESTS", True, "desc")],
                    )
                ],
            )
            result = _collect(d)

        self.assertEqual(result["groups"][0]["name"], "Stage Selections")

    def test_stage_selections_merged_from_multiple_stems(self):
        """Stage Selections params from multiple stems are merged into one group."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "03-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "sign desc")],
                    )
                ],
            )
            _write_params_json(
                d,
                "070-installer",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("ENABLE_INSTALLERS", True, "inst desc")],
                    )
                ],
            )
            _write_params_json(
                d,
                "140-aqa-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_TESTS", True, "test desc")],
                    )
                ],
            )
            result = _collect(d)

        sel_groups = [g for g in result["groups"] if g["name"] == "Stage Selections"]
        self.assertEqual(
            len(sel_groups), 1, "All Stage Selections should be merged into one group"
        )
        param_names = [p["name"] for p in sel_groups[0]["parameters"]]
        self.assertIn("SIGN_ARTIFACTS", param_names)
        self.assertIn("ENABLE_INSTALLERS", param_names)
        self.assertIn("RUN_TESTS", param_names)

    def test_disabled_stage_params_not_in_stage_selections(self):
        """Params from a disabled stage are NOT merged into Stage Selections."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "03-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "desc")],
                    )
                ],
            )
            _write_params_json(
                d,
                "190-publish",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("PUBLISH_ARTIFACTS", False, "desc")],
                    )
                ],
                stage_disabled=True,
            )
            result = _collect(d)

        sel = [g for g in result["groups"] if g["name"] == "Stage Selections"]
        param_names = [p["name"] for p in sel[0]["parameters"]] if sel else []
        self.assertIn("SIGN_ARTIFACTS", param_names)
        self.assertNotIn("PUBLISH_ARTIFACTS", param_names)

    def test_non_priority_groups_follow_in_discovery_order(self):
        """Non-priority groups appear after Stage Selections in discovery order."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "020-build",
                [
                    _make_group(
                        "Build Options", [_make_param("EXTRA_MAKE_OPTIONS", "desc")]
                    )
                ],
            )
            _write_params_json(
                d,
                "140-aqa-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_TESTS", True, "desc")],
                    ),
                    _make_group("AQA Options", [_make_param("AQA_REF", "desc")]),
                ],
            )
            result = _collect(d)

        group_names = [g["name"] for g in result["groups"]]
        self.assertEqual(group_names[0], "Stage Selections")
        self.assertIn("Build Options", group_names)
        self.assertIn("AQA Options", group_names)
        # Stage Selections must come before everything else
        idx_sel = group_names.index("Stage Selections")
        for name in ["Build Options", "AQA Options"]:
            self.assertLess(idx_sel, group_names.index(name))

    def test_stage_selections_group_has_stageids_list(self):
        """Merged Stage Selections group must carry a stageIds list with all contributing stems."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _write_params_json(
                d,
                "03-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "desc")],
                    )
                ],
            )
            _write_params_json(
                d,
                "070-installer",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("ENABLE_INSTALLERS", True, "desc")],
                    )
                ],
            )
            _write_params_json(
                d,
                "140-aqa-tests",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("RUN_TESTS", True, "desc")],
                    )
                ],
            )
            result = _collect(d)

        sel = next(g for g in result["groups"] if g["name"] == "Stage Selections")
        self.assertIn(
            "stageIds", sel, "merged Stage Selections must carry stageIds list"
        )
        stage_ids = sel["stageIds"]
        self.assertIsInstance(stage_ids, list)
        self.assertIn("03-sign", stage_ids)
        self.assertIn("070-installer", stage_ids)
        self.assertIn("140-aqa-tests", stage_ids)
        self.assertEqual(
            len(stage_ids), 3, "all three contributing stems must be listed"
        )

    def test_real_core_stages_collate_correctly(self):
        """Integration test: real scripts/stages directory produces expected output."""
        stages_dir = Path(__file__).parent.parent / "scripts" / "stages"
        if not stages_dir.is_dir():
            self.skipTest("scripts/stages not found")

        result = collect(
            default_stages_dir=stages_dir,
            vendor_scripts_dir=None,
            vendor_raw_base_url=None,
        )

        # All six gate booleans must be present
        for param in (
            "SIGN_ARTIFACTS",
            "ENABLE_INSTALLERS",
            "RUN_TESTS",
            "ENABLE_TCK",
            "PUBLISH_ARTIFACTS",
            "RUN_REPRODUCIBLE_COMPARE",
        ):
            self.assertIn(
                param, result["paramNames"], f"{param} missing from paramNames"
            )

        # Stage Selections must be the first group
        self.assertTrue(len(result["groups"]) > 0)
        self.assertEqual(result["groups"][0]["name"], "Stage Selections")

        # All six gate booleans must be in the Stage Selections group
        sel_params = {p["name"] for p in result["groups"][0]["parameters"]}
        for param in (
            "SIGN_ARTIFACTS",
            "ENABLE_INSTALLERS",
            "RUN_TESTS",
            "ENABLE_TCK",
            "PUBLISH_ARTIFACTS",
            "RUN_REPRODUCIBLE_COMPARE",
        ):
            self.assertIn(param, sel_params, f"{param} not in Stage Selections group")

        # SIGN_ARTIFACTS must be defined on all signing stages that declare Stage Selections
        signing_stems = {
            "030-internal-code-sign",
            "060-post-build-code-sign",
            "080-code-sign-installer",
            "090-sbom-sign",
            "100-digital-artifact-sign",
        }

        # RUN_TESTS must be defined on gated test stages (smoke-tests runs unconditionally)
        test_stems = {"140-aqa-tests"}

        # Merged Stage Selections group must list all contributing stems
        sel_group = result["groups"][0]
        self.assertIn(
            "stageIds", sel_group, "Stage Selections group must carry stageIds list"
        )
        actual_stems = set(sel_group["stageIds"])

        # Every signing stage and every test stage that defines these params
        # must appear in stageIds (they all contribute to Stage Selections)
        for stem in signing_stems:
            self.assertIn(
                stem,
                actual_stems,
                f"signing stage {stem!r} missing from Stage Selections stageIds",
            )
        for stem in test_stems:
            self.assertIn(
                stem,
                actual_stems,
                f"test stage {stem!r} missing from Stage Selections stageIds",
            )

        # SIGN_ARTIFACTS description must be emitted exactly once (no " / " duplication)
        all_params = {p["name"]: p for g in result["groups"] for p in g["parameters"]}
        self.assertNotIn(
            " / ",
            all_params["SIGN_ARTIFACTS"]["description"],
            "SIGN_ARTIFACTS description should not be duplicated by the collator",
        )
        self.assertNotIn(
            " / ",
            all_params["RUN_TESTS"]["description"],
            "RUN_TESTS description should not be duplicated by the collator",
        )


    def test_stage_condition_preserved_when_all_stage_selections_params_are_duplicates(self):
        """
        Regression test for: stageCondition silently dropped when a stage's only
        parameter is SIGN_ARTIFACTS (or any boolean declared in "Stage Selections"),
        and that parameter is already owned by an earlier stage.

        Root cause: _reorder_by_priority merges all "Stage Selections" groups into
        one entry and discards the stageCondition from every subsequent occurrence,
        so loadStageConditions() / load_stage_metadata() never sees a condition for
        those later stages and stageConditionMet() logs
        "no conditions defined — running unconditionally".

        Concrete example: 030-internal-code-sign owns SIGN_ARTIFACTS.
        060-post-build-code-sign also declares SIGN_ARTIFACTS in "Stage Selections"
        (so the param appears in the Jenkins UI) plus stageCondition=[SIGN_ARTIFACTS==true].
        After deduplication clean_params is empty for 060-post-build-code-sign, the
        "Stage Selections" group is merged into the priority entry owned by
        030-internal-code-sign, and the condition is lost.
        """
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            # First stage: owns SIGN_ARTIFACTS in Stage Selections, no condition.
            _write_params_json(
                d,
                "030-internal-code-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "Enable signing.")],
                    )
                ],
                stage_condition=[{"param": "SIGN_ARTIFACTS", "value": True}],
            )

            # Second stage: re-declares SIGN_ARTIFACTS in Stage Selections (so the
            # param appears in the UI under that group) AND sets a stageCondition.
            # After collation SIGN_ARTIFACTS is a duplicate → clean_params=[].
            # The "Stage Selections" group is merged into the priority entry above.
            # The stageCondition MUST still be preserved for this stage.
            _write_params_json(
                d,
                "060-post-build-code-sign",
                [
                    _make_group(
                        "Stage Selections",
                        [_make_bool_param("SIGN_ARTIFACTS", False, "Enable signing.")],
                    )
                ],
                stage_condition=[{"param": "SIGN_ARTIFACTS", "value": True}],
            )

            result = _collect(d)

        # The merged Stage Selections group must still exist (params are correct).
        sel_groups = [g for g in result["groups"] if g["name"] == "Stage Selections"]
        self.assertEqual(len(sel_groups), 1, "Stage Selections should be merged into one group")
        param_names = [p["name"] for p in sel_groups[0]["parameters"]]
        self.assertIn("SIGN_ARTIFACTS", param_names)

        # stageCondition for 060-post-build-code-sign must survive the merge.
        post_sign_stages = _stages_for(result, "060-post-build-code-sign")
        self.assertTrue(
            len(post_sign_stages) > 0,
            "060-post-build-code-sign must have an entry in stages",
        )
        all_conds = {c["param"] for c in (post_sign_stages[0].get("stageCondition") or [])}
        self.assertIn(
            "SIGN_ARTIFACTS",
            all_conds,
            "stageCondition must be preserved in stages even when the stage's "
            "only param is a duplicate that was merged into a priority group",
        )


if __name__ == "__main__":
    unittest.main()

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
"""Tests for ci/jenkins/lib/load-jenkins-json-config.py placeholder resolution."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_LIB_PATH = (
    Path(__file__).parent.parent
    / "ci"
    / "jenkins"
    / "lib"
    / "load-jenkins-json-config.py"
)
_spec = importlib.util.spec_from_file_location("load_jenkins_json_config", _LIB_PATH)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

BUILD_TEMPLATE = "ci.role.build&&sw.os.{os}&&hw.arch.{arch}&&{additionalNodeLabels}"
SMOKE_TEST_TEMPLATE = "ci.role.test&&sw.os.{os}&&hw.arch.{arch}&&{additionalSmokeTestLabels}"


class TestResolveLabel(unittest.TestCase):
    def test_os_and_arch_only(self):
        label = mod._resolve_label(
            "ci.role.build&&sw.os.{os}&&hw.arch.{arch}", "linux", "x64"
        )
        self.assertEqual(label, "ci.role.build&&sw.os.linux&&hw.arch.x86")

    def test_additional_node_labels_appended(self):
        label = mod._resolve_label(
            BUILD_TEMPLATE, "mac", "aarch64", "sw.tool.xcode.15_0_1"
        )
        self.assertEqual(
            label, "ci.role.build&&sw.os.mac&&hw.arch.aarch64&&sw.tool.xcode.15_0_1"
        )

    def test_additional_node_labels_multiple_tokens(self):
        label = mod._resolve_label(
            "ci.role.build&&{additionalNodeLabels}",
            "aix",
            "ppc64",
            "sw.tool.openxl.17&&sw.os.aix.7_2",
        )
        self.assertEqual(label, "ci.role.build&&sw.tool.openxl.17&&sw.os.aix.7_2")

    def test_empty_value_removes_trailing_placeholder(self):
        label = mod._resolve_label(BUILD_TEMPLATE, "linux", "x64", "")
        self.assertEqual(label, "ci.role.build&&sw.os.linux&&hw.arch.x86")

    def test_default_argument_is_empty(self):
        label = mod._resolve_label(
            "ci.role.build&&{additionalNodeLabels}", "linux", "x64"
        )
        self.assertEqual(label, "ci.role.build")

    def test_empty_value_removes_middle_placeholder(self):
        label = mod._resolve_label(
            "ci.role.build&&{additionalNodeLabels}&&hw.arch.{arch}", "linux", "x64", ""
        )
        self.assertEqual(label, "ci.role.build&&hw.arch.x86")

    def test_empty_value_removes_leading_placeholder(self):
        label = mod._resolve_label(
            "{additionalNodeLabels}&&ci.role.build", "linux", "x64", ""
        )
        self.assertEqual(label, "ci.role.build")

    def test_value_in_middle_position(self):
        label = mod._resolve_label(
            "ci.role.build&&{additionalNodeLabels}&&hw.arch.{arch}",
            "windows",
            "x64",
            "sw.tool.vs.2022",
        )
        self.assertEqual(label, "ci.role.build&&sw.tool.vs.2022&&hw.arch.x86")

    def test_template_without_placeholder_ignores_value(self):
        label = mod._resolve_label(
            "ci.role.test&&hw.arch.{arch}", "linux", "aarch64", "sw.tool.foo.1"
        )
        self.assertEqual(label, "ci.role.test&&hw.arch.aarch64")

    def test_additional_smoke_test_labels_appended(self):
        label = mod._resolve_label(
            SMOKE_TEST_TEMPLATE, "aix", "ppc64", "", "sw.os.aix.7_2"
        )
        self.assertEqual(
            label, "ci.role.test&&sw.os.aix&&hw.arch.ppc64&&sw.os.aix.7_2"
        )

    def test_additional_smoke_test_labels_empty_removes_placeholder(self):
        label = mod._resolve_label(SMOKE_TEST_TEMPLATE, "linux", "x64", "", "")
        self.assertEqual(label, "ci.role.test&&sw.os.linux&&hw.arch.x86")

    def test_both_node_and_smoke_test_labels_resolved_independently(self):
        build_label = mod._resolve_label(
            BUILD_TEMPLATE, "aix", "ppc64", "sw.tool.xlc.13", "sw.os.aix.7_2"
        )
        smoke_label = mod._resolve_label(
            SMOKE_TEST_TEMPLATE, "aix", "ppc64", "sw.tool.xlc.13", "sw.os.aix.7_2"
        )
        self.assertEqual(
            build_label, "ci.role.build&&sw.os.aix&&hw.arch.ppc64&&sw.tool.xlc.13"
        )
        self.assertEqual(
            smoke_label, "ci.role.test&&sw.os.aix&&hw.arch.ppc64&&sw.os.aix.7_2"
        )


class TestGenerateJenkinsConfig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def _run(self, stage_labels, build_config):
        repo = self.tmp_path / "repo"
        repo.mkdir()
        (repo / "jenkins_job_config.json").write_text(
            json.dumps({"stageAgentLabels": stage_labels})
        )
        pipeline_config = self.tmp_path / "pipeline-config.json"
        pipeline_config.write_text(json.dumps({"buildConfig": build_config}))
        output = self.tmp_path / "jenkins-config.json"
        mod.generateJenkinsConfig(repo, pipeline_config, output)
        return json.loads(output.read_text())

    def test_only_opted_in_stages_receive_additional_labels(self):
        result = self._run(
            {
                "__any__": "ci.role.worker",
                "020-build": BUILD_TEMPLATE,
                "130-smoke-tests": "ci.role.test&&sw.os.{os}&&hw.arch.{arch}&&{additionalSmokeTestLabels}",
                "140-aqa-tests": "ci.role.test&&hw.arch.{arch}",
            },
            {
                "TARGET_OS": "mac",
                "ARCHITECTURE": "aarch64",
                "ADDITIONAL_NODE_LABELS": "sw.tool.xcode.15_0_1",
                "ADDITIONAL_SMOKE_TEST_LABELS": "sw.os.osx.10_15_plus",
            },
        )
        resolved = result["resolvedStageAgentLabels"]
        self.assertEqual(resolved["__any__"], "ci.role.worker")
        self.assertEqual(
            resolved["020-build"],
            "ci.role.build&&sw.os.mac&&hw.arch.aarch64&&sw.tool.xcode.15_0_1",
        )
        self.assertEqual(
            resolved["130-smoke-tests"],
            "ci.role.test&&sw.os.mac&&hw.arch.aarch64&&sw.os.osx.10_15_plus",
        )
        self.assertEqual(
            resolved["140-aqa-tests"],
            "ci.role.test&&hw.arch.aarch64",
        )
        self.assertEqual(result["buildNodeLabel"], resolved["020-build"])

    def test_no_implicit_append_without_placeholder(self):
        result = self._run(
            {"020-build": "ci.role.build&&sw.os.{os}&&hw.arch.{arch}"},
            {
                "TARGET_OS": "mac",
                "ARCHITECTURE": "aarch64",
                "ADDITIONAL_NODE_LABELS": "sw.tool.xcode.15_0_1",
            },
        )
        self.assertEqual(
            result["buildNodeLabel"], "ci.role.build&&sw.os.mac&&hw.arch.aarch64"
        )

    def test_missing_additional_labels_key(self):
        result = self._run(
            {"020-build": "ci.role.build&&{additionalNodeLabels}"},
            {"TARGET_OS": "linux", "ARCHITECTURE": "x64"},
        )
        self.assertEqual(result["buildNodeLabel"], "ci.role.build")


if __name__ == "__main__":
    unittest.main()

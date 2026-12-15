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
"""Tests for scripts/lib/load-pipeline-config-json.py flat-config handling."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPT = (
    Path(__file__).parent.parent / "scripts" / "lib" / "load-pipeline-config-json.py"
)

_ADOPTIUM_CFG = {
    "defaultVariant": "temurin",
    "configFilePrefix": "configurations/",
    "repository": {
        "buildRepoUrl": "https://example.invalid/temurin-build.git",
        "buildBranch": "master",
        "aqaRepoUrl": "https://example.invalid/aqa-tests.git",
        "aqaBranch": "master",
    },
}


class TestLoadPipelineConfigJson(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def _run(self, platform_config):
        repo = self.tmp_path / "repo"
        (repo / "configurations").mkdir(parents=True, exist_ok=True)
        (repo / "adoptium_pipeline_config.json").write_text(json.dumps(_ADOPTIUM_CFG))
        (repo / "configurations" / "jdk21_pipeline_config.json").write_text(
            json.dumps(
                {
                    "version": "jdk21",
                    "openjdkVersion": "jdk21u",
                    "buildConfigurations": {"aarch64_mac": platform_config},
                }
            )
        )
        out = self.tmp_path / "out"
        result = subprocess.run(
            [
                sys.executable,
                str(_SCRIPT),
                "--jdk-version",
                "jdk21",
                "--variant",
                "temurin",
                "--target-os",
                "mac",
                "--architecture",
                "aarch64",
                "--config-repo-path",
                str(repo),
                "--output-dir",
                str(out),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return result, out / "pipeline-config.json"

    def test_flat_config_exposes_additional_node_labels(self):
        result, output = self._run(
            {
                "os": "mac",
                "arch": "aarch64",
                "additionalNodeLabels": "sw.tool.xcode.15_0_1",
                "buildArgs": "--create-jre-image",
            }
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        build_config = json.loads(output.read_text())["buildConfig"]
        self.assertEqual(build_config["ADDITIONAL_NODE_LABELS"], "sw.tool.xcode.15_0_1")
        self.assertEqual(build_config["BUILD_ARGS"], "--create-jre-image")
        # additionalNodeLabels are only added to stage labels via the placeholder
        self.assertEqual(
            build_config["NODE_LABEL"], "ci.role.build&&sw.os.mac&&hw.arch.aarch64"
        )

    def test_flat_config_exposes_additional_test_labels(self):
        result, output = self._run(
            {
                "os": "aix",
                "arch": "ppc64",
                "additionalTestLabels": "sw.os.aix.7_2",
            }
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        build_config = json.loads(output.read_text())["buildConfig"]
        self.assertEqual(build_config["ADDITIONAL_TEST_LABELS"], "sw.os.aix.7_2")

    def test_flat_config_exposes_additional_test_params(self):
        result, output = self._run(
            {
                "os": "linux",
                "arch": "x64",
                "additionalTestParams": {
                    "CLOUD_PROVIDER": "azure",
                    "TIME_LIMIT": "30",
                    "SPECIAL_FLAG": True,
                },
            }
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        build_config = json.loads(output.read_text())["buildConfig"]
        self.assertEqual(
            build_config["ADDITIONAL_TEST_PARAMS"],
            {"CLOUD_PROVIDER": "azure", "TIME_LIMIT": "30", "SPECIAL_FLAG": True},
        )

    def test_missing_additional_node_labels_is_empty(self):
        result, output = self._run({"os": "mac", "arch": "aarch64"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        build_config = json.loads(output.read_text())["buildConfig"]
        self.assertEqual(build_config["ADDITIONAL_NODE_LABELS"], "")
        self.assertEqual(build_config["ADDITIONAL_TEST_LABELS"], "")
        self.assertEqual(build_config["ADDITIONAL_TEST_PARAMS"], {})

    def test_variant_map_fails_hard(self):
        for field in (
            "buildArgs",
            "configureArgs",
            "dockerImage",
            "dockerFile",
            "additionalNodeLabels",
            "additionalTestLabels",
            "additionalTestParams",
        ):
            with self.subTest(field=field):
                result, output = self._run(
                    {
                        "os": "mac",
                        "arch": "aarch64",
                        field: {"temurin": "value", "openj9": "other"},
                    }
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(field, result.stderr)
                self.assertIn("--variant", result.stderr)
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()

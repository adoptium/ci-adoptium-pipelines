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
"""Tests for tools/migrate-groovy-pipeline-configs.py variant flattening."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_TOOL_PATH = (
    Path(__file__).parent.parent / "tools" / "migrate-groovy-pipeline-configs.py"
)
_spec = importlib.util.spec_from_file_location(
    "migrate_groovy_pipeline_configs", _TOOL_PATH
)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


class TestFlattenVariantFields(unittest.TestCase):
    def test_plain_string_unchanged(self):
        cfg = {"os": "linux", "buildArgs": "--create-jre-image"}
        dropped = mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"os": "linux", "buildArgs": "--create-jre-image"})
        self.assertEqual(dropped, [])

    def test_variant_map_flattened(self):
        cfg = {
            "buildArgs": {"temurin": "--a", "hotspot": "--b"},
            "configureArgs": {"openj9": "--x", "temurin": "--y"},
        }
        dropped = mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"buildArgs": "--a", "configureArgs": "--y"})
        self.assertEqual(dropped, [])

    def test_other_variant_selected(self):
        cfg = {"buildArgs": {"temurin": "--a", "hotspot": "--b"}}
        mod.flatten_variant_fields(cfg, "hotspot")
        self.assertEqual(cfg, {"buildArgs": "--b"})

    def test_default_fallback(self):
        cfg = {"dockerImage": {"default": "img:latest", "openj9": "img:j9"}}
        dropped = mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"dockerImage": "img:latest"})
        self.assertEqual(dropped, [])

    def test_variant_wins_over_default(self):
        cfg = {"dockerImage": {"default": "img:latest", "temurin": "img:tem"}}
        mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"dockerImage": "img:tem"})

    def test_missing_variant_drops_property(self):
        cfg = {
            "os": "linux",
            "dockerFile": {"openj9": "pipelines/build/dockerFiles/cuda.dockerfile"},
            "buildArgs": {"temurin": "--a"},
        }
        dropped = mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"os": "linux", "buildArgs": "--a"})
        self.assertEqual(dropped, ["dockerFile"])

    def test_non_dict_values_preserved(self):
        cfg = {"cleanWorkspaceAfterBuild": True, "crossCompile": {"temurin": "x64"}}
        mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"cleanWorkspaceAfterBuild": True, "crossCompile": "x64"})


class TestFlattenedHelpers(unittest.TestCase):
    def test_additional_node_labels_migrated_after_flatten(self):
        cfg = {
            "additionalNodeLabels": {
                "temurin": "openxl17&&aix720",
                "openj9": "xlc16&&aix715",
            }
        }
        mod.flatten_variant_fields(cfg, "temurin")
        mod.migrate_additional_node_labels(cfg)
        self.assertEqual(
            cfg["additionalNodeLabels"], "sw.tool.openxl.17&&sw.os.aix.7_2"
        )

    def test_additional_node_labels_absent(self):
        cfg = {"os": "linux"}
        mod.migrate_additional_node_labels(cfg)
        self.assertEqual(cfg, {"os": "linux"})

    def test_additional_test_labels_migrated_after_flatten(self):
        cfg = {"additionalTestLabels": {"temurin": "aix720", "openj9": "aix715"}}
        mod.flatten_variant_fields(cfg, "temurin")
        mod.migrate_additional_test_labels(cfg)
        self.assertEqual(cfg["additionalTestLabels"], "sw.os.aix.7_2")

    def test_additional_test_labels_negated_token(self):
        cfg = {"additionalTestLabels": "!sw.os.osx.10_11&&!xcode15.0.1"}
        mod.migrate_additional_test_labels(cfg)
        self.assertEqual(
            cfg["additionalTestLabels"], "!sw.os.osx.10_11&&!sw.tool.xcode.15_0_1"
        )

    def test_additional_test_params_flattened_not_dropped(self):
        cfg = {
            "additionalTestParams": {
                "temurin": {"CLOUD_PROVIDER": "azure"},
                "openj9": {"CLOUD_PROVIDER": "gha"},
            }
        }
        mod.flatten_variant_fields(cfg, "temurin")
        self.assertEqual(cfg, {"additionalTestParams": {"CLOUD_PROVIDER": "azure"}})

    def test_create_sbom_stripped_after_flatten(self):
        cfg = {"buildArgs": {"temurin": "--create-jre-image --create-sbom --foo"}}
        mod.flatten_variant_fields(cfg, "temurin")
        mod._strip_create_sbom_from_build_args(cfg)
        self.assertEqual(cfg["buildArgs"], "--create-jre-image --foo")


class TestGeneratedConfigs(unittest.TestCase):
    def test_adoptium_config_uses_variant(self):
        cfg = mod.generate_adoptium_pipeline_config(
            [{"version": "jdk21", "enabled": True}], "hotspot"
        )
        self.assertEqual(cfg["defaultVariant"], "hotspot")

    def test_jenkins_config_uses_variant(self):
        cfg = mod.generate_jenkins_job_config("hotspot")
        params = cfg["deployments"][0]["jobConfiguration"]["defaultParameters"]
        self.assertEqual(params["VARIANT"], "hotspot")

    def test_build_stage_label_has_additional_node_labels_placeholder(self):
        cfg = mod.generate_jenkins_job_config("temurin")
        self.assertTrue(
            cfg["stageAgentLabels"]["020-build"].endswith("&&{additionalNodeLabels}")
        )

    def test_pipeline_base_folder_is_emitted_first(self):
        cfg = mod.generate_jenkins_job_config("temurin")
        self.assertEqual(cfg["pipelineBaseFolder"], "Adoptium_Pipelines")
        self.assertEqual(next(iter(cfg)), "pipelineBaseFolder")

    def test_test_stages_use_test_role(self):
        labels = mod.generate_jenkins_job_config("temurin")["stageAgentLabels"]
        for stage_id, label in labels.items():
            if "test" in stage_id:
                self.assertTrue(
                    label.startswith("ci.role.test&&"),
                    f"{stage_id} -> {label}",
                )


_GROOVY = """\
class Config_jdk21u {
  final Map<String, Map<String, ?>> buildConfigurations = [
    x64Linux: [
      os: 'linux',
      arch: 'x64',
      dockerFile: [
        openj9: 'pipelines/build/dockerFiles/cuda.dockerfile'
      ],
      configureArgs: [
        openj9: '--enable-dtrace',
        temurin: '--enable-dtrace'
      ],
      buildArgs: [
        temurin: '--create-jre-image --create-sbom',
        hotspot: '--create-jre-image'
      ]
    ],
    ppc64Aix: [
      os: 'aix',
      arch: 'ppc64',
      additionalNodeLabels: [
        temurin: 'openxl17&&aix720',
        openj9: 'xlc16&&aix715'
      ],
      buildArgs: [
        temurin: '--create-jre-image'
      ]
    ]
  ]
}
"""


class TestCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(_TOOL_PATH), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_variant_is_required(self):
        result = self._run(
            "--source", str(self.tmp_path), "--output", str(self.tmp_path / "out")
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--variant", result.stderr)

    def test_end_to_end_flattens(self):
        src = self.tmp_path / "src"
        src.mkdir()
        (src / "jdk21u_pipeline_config.groovy").write_text(_GROOVY)
        out = self.tmp_path / "out"

        result = self._run(
            "--source",
            str(src),
            "--output",
            str(out),
            "--variant",
            "temurin",
            "--verbose",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        config = json.loads(
            (out / "configurations" / "jdk21_pipeline_config.json").read_text()
        )
        linux = config["buildConfigurations"]["x86-64_linux"]
        self.assertEqual(linux["configureArgs"], "--enable-dtrace")
        self.assertEqual(linux["buildArgs"], "--create-jre-image")
        self.assertNotIn("dockerFile", linux)
        aix = config["buildConfigurations"]["ppc64_aix"]
        self.assertEqual(
            aix["additionalNodeLabels"], "sw.tool.openxl.17&&sw.os.aix.7_2"
        )
        self.assertEqual(aix["buildArgs"], "--create-jre-image")
        self.assertIn("x86-64_linux: dockerFile", result.stdout.replace("jdk21 ", ""))

        adoptium = json.loads((out / "adoptium_pipeline_config.json").read_text())
        self.assertEqual(adoptium["defaultVariant"], "temurin")
        jenkins = json.loads((out / "jenkins_job_config.json").read_text())
        params = jenkins["deployments"][0]["jobConfiguration"]["defaultParameters"]
        self.assertEqual(params["VARIANT"], "temurin")

    def test_dry_run_reports_variant(self):
        result = self._run(
            "--source",
            str(self.tmp_path),
            "--output",
            str(self.tmp_path / "o"),
            "--variant",
            "hotspot",
            "--dry-run",
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("hotspot", result.stdout)


if __name__ == "__main__":
    unittest.main()

#!/bin/bash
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
# Test script for RELEASE_TYPE parameter validation in load-pipeline-config-json.py

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_SCRIPT="${SCRIPT_DIR}/../scripts/lib/load-pipeline-config-json.py"

FAILED_TESTS=0
TOTAL_TESTS=0

# Create temporary mock config repository fixture
TEMP_DIR=$(mktemp -d)
trap 'rm -rf "${TEMP_DIR}"' EXIT

mkdir -p "${TEMP_DIR}/configurations" "${TEMP_DIR}/out"

cat >"${TEMP_DIR}/adoptium_pipeline_config.json" <<'EOF'
{
  "repository": {
    "buildBranch": "master",
    "buildRepoUrl": "https://github.com/adoptium/temurin-build",
    "aqaBranch": "master",
    "aqaRepoUrl": "https://github.com/adoptium/aqa-tests"
  },
  "defaultVariant": "temurin",
  "configFilePrefix": "configurations/"
}
EOF

cat >"${TEMP_DIR}/configurations/jdk21u_pipeline_config.json" <<'EOF'
{
  "openjdkVersion": "jdk21u",
  "buildConfigurations": {
    "x86-64_linux": {
      "buildArgs": "",
      "configureArgs": ""
    }
  }
}
EOF

assert_exit_code() {
	local test_name="$1"
	local actual_rc="$2"
	local expected_rc="$3"
	TOTAL_TESTS=$((TOTAL_TESTS + 1))

	if [[ "${actual_rc}" -eq "${expected_rc}" ]]; then
		echo "  ✓ PASS: ${test_name} (exit code ${actual_rc})"
		return 0
	else
		echo "  ✗ FAIL: ${test_name}"
		echo "    Expected exit code: ${expected_rc}"
		echo "    Actual exit code:   ${actual_rc}"
		FAILED_TESTS=$((FAILED_TESTS + 1))
		return 1
	fi
}

echo "=========================================="
echo "Testing RELEASE_TYPE Parameter Validation"
echo "=========================================="
echo ""

# Test 1: Valid value - NIGHTLY
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--release-type NIGHTLY \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 1: Valid value - NIGHTLY" "$?" 0

# Test 2: Valid value - WEEKLY
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--release-type WEEKLY \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 2: Valid value - WEEKLY" "$?" 0

# Test 3: Valid value - RELEASE
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--release-type RELEASE \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 3: Valid value - RELEASE" "$?" 0

# Test 4: Valid value - case-insensitive 'nightly' (lowercase accepted)
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--release-type nightly \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 4: Case-insensitive value - 'nightly' (lowercase)" "$?" 0

# Test 5: Invalid value - 'RELASE' (typo)
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--release-type RELASE \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 5: Invalid value - 'RELASE' (typo rejected)" "$?" 1

# Test 6: Invalid value - 'FOOBAR' (random string)
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--release-type FOOBAR \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 6: Invalid value - 'FOOBAR' (rejected)" "$?" 1

# Test 7: No --release-type provided (should default to NIGHTLY)
python3 "${PYTHON_SCRIPT}" \
	--jdk-version jdk21u \
	--variant temurin \
	--target-os linux \
	--architecture x64 \
	--config-repo-path "${TEMP_DIR}" \
	--output-dir "${TEMP_DIR}/out" >/dev/null 2>&1
assert_exit_code "Test 7: No --release-type provided (defaults to NIGHTLY)" "$?" 0

echo ""
echo "=========================================="
echo "Summary: $((TOTAL_TESTS - FAILED_TESTS))/${TOTAL_TESTS} tests passed"
echo "=========================================="

if [[ "${FAILED_TESTS}" -gt 0 ]]; then
	exit 1
fi
exit 0

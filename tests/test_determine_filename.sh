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
# Test script for determine_filename function

set -uo pipefail

# Source the utilities
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../scripts/lib/logging-utils.sh"
source "${SCRIPT_DIR}/../scripts/lib/artifact-utils.sh"

FAILED_TESTS=0
TOTAL_TESTS=0

assert_equals() {
	local test_name="$1"
	local actual="$2"
	local expected="$3"
	TOTAL_TESTS=$((TOTAL_TESTS + 1))

	if [[ "${actual}" == "${expected}" ]]; then
		echo "  ✓ PASS: ${test_name}"
		return 0
	else
		echo "  ✗ FAIL: ${test_name}"
		echo "    Expected: ${expected}"
		echo "    Actual:   ${actual}"
		FAILED_TESTS=$((FAILED_TESTS + 1))
		return 1
	fi
}

assert_matches() {
	local test_name="$1"
	local actual="$2"
	local pattern="$3"
	TOTAL_TESTS=$((TOTAL_TESTS + 1))

	if [[ "${actual}" =~ ${pattern} ]]; then
		echo "  ✓ PASS: ${test_name}"
		return 0
	else
		echo "  ✗ FAIL: ${test_name}"
		echo "    Expected to match pattern: ${pattern}"
		echo "    Actual:                    ${actual}"
		FAILED_TESTS=$((FAILED_TESTS + 1))
		return 1
	fi
}

assert_failure() {
	local test_name="$1"
	local exit_code="$2"
	TOTAL_TESTS=$((TOTAL_TESTS + 1))

	if [[ "${exit_code}" -ne 0 ]]; then
		echo "  ✓ PASS: ${test_name}"
		return 0
	else
		echo "  ✗ FAIL: ${test_name} (expected non-zero exit code, got 0)"
		FAILED_TESTS=$((FAILED_TESTS + 1))
		return 1
	fi
}

echo "=========================================="
echo "Testing determine_filename Function"
echo "=========================================="
echo ""

# Test 1: JDK 21 Linux x64 Temurin with SCM_REF
export JAVA_TO_BUILD="jdk21u"
export ARCHITECTURE="x64"
export TARGET_OS="linux"
export VARIANT="temurin"
export SCM_REF="jdk-21.0.5+11"
determine_filename >/dev/null 2>&1
assert_equals "Test 1: JDK 21 Linux x64 Temurin with SCM_REF" "${FILENAME}" "OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"

# Test 2: JDK 17 Windows aarch64 OpenJ9 with SCM_REF
export JAVA_TO_BUILD="jdk17u"
export ARCHITECTURE="aarch64"
export TARGET_OS="windows"
export VARIANT="openj9"
export SCM_REF="jdk-17.0.10+7"
determine_filename >/dev/null 2>&1
assert_equals "Test 2: JDK 17 Windows aarch64 OpenJ9 with SCM_REF" "${FILENAME}" "OpenJDK17U-jdk_aarch64_windows_openj9_17.0.10_7.zip"

# Test 3: JDK 8 Mac x64 Hotspot with SCM_REF
export JAVA_TO_BUILD="jdk8u"
export ARCHITECTURE="x64"
export TARGET_OS="mac"
export VARIANT="hotspot"
export SCM_REF="jdk8u412-b08"
determine_filename >/dev/null 2>&1
assert_equals "Test 3: JDK 8 Mac x64 Hotspot with SCM_REF" "${FILENAME}" "OpenJDK8U-jdk_x64_mac_hotspot_8u412b08.tar.gz"

# Test 4: JDK 11 Linux x64 Temurin without SCM_REF (uses timestamp)
export JAVA_TO_BUILD="jdk11u"
export ARCHITECTURE="x64"
export TARGET_OS="linux"
export VARIANT="temurin"
unset SCM_REF
determine_filename >/dev/null 2>&1
assert_matches "Test 4: JDK 11 Linux x64 Temurin without SCM_REF (timestamp)" "${FILENAME}" "^OpenJDK11U-jdk_x64_linux_hotspot_[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{2}-[0-9]{2}\.tar\.gz$"

# Test 5: JDK (head) Linux x64 Temurin
export JAVA_TO_BUILD="jdk"
export ARCHITECTURE="x64"
export TARGET_OS="linux"
export VARIANT="temurin"
export SCM_REF="jdk-24+12"
determine_filename >/dev/null 2>&1
assert_equals "Test 5: JDK (head) Linux x64 Temurin" "${FILENAME}" "OpenJDK-jdk_x64_linux_hotspot_24_12.tar.gz"

# Test 6: JDK 21 AIX ppc64 Temurin
export JAVA_TO_BUILD="jdk21u"
export ARCHITECTURE="ppc64"
export TARGET_OS="aix"
export VARIANT="temurin"
export SCM_REF="jdk-21.0.5+11"
determine_filename >/dev/null 2>&1
assert_equals "Test 6: JDK 21 AIX ppc64 Temurin" "${FILENAME}" "OpenJDK21U-jdk_ppc64_aix_hotspot_21.0.5_11.tar.gz"

# Test 7: Missing required variables (should fail)
unset JAVA_TO_BUILD
export ARCHITECTURE="x64"
export TARGET_OS="linux"
export VARIANT="temurin"
set +e
set +u
determine_filename >/dev/null 2>&1
rc=$?
set -e
set -u
assert_failure "Test 7: Missing required variables (fails as expected)" "${rc}"

# Test 8: Lowercase java_to_build (should be converted to uppercase)
export JAVA_TO_BUILD="jdk21u"
export ARCHITECTURE="x64"
export TARGET_OS="linux"
export VARIANT="temurin"
export SCM_REF="jdk-21.0.5+11"
determine_filename >/dev/null 2>&1
assert_equals "Test 8: Lowercase java_to_build (converted to uppercase)" "${FILENAME}" "OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz"

echo ""
echo "=========================================="
echo "Summary: $((TOTAL_TESTS - FAILED_TESTS))/${TOTAL_TESTS} tests passed"
echo "=========================================="

if [[ "${FAILED_TESTS}" -gt 0 ]]; then
	exit 1
fi
exit 0

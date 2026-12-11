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
# detect-ga-tag.sh
#
# CI-agnostic trigger script: detects the latest upstream GA tag on monitorRepo
# matching gaTagPattern, resolves the highest-numbered build tag at the same
# commit SHA, then finds the corresponding mirror build tag matching
# buildTagPattern, and writes the result to $TARGET_DIR/trigger-result.json.
#
# Logic (vendor-agnostic):
#   1. Find the latest GA tag on monitorRepo matching gaTagPattern.
#      e.g. gaTagPattern "jdk-21\..+-ga$" matches "jdk-21.0.12.1-ga"
#   2. Resolve the commit SHA the GA tag points at.
#   3. Strip the GA suffix ("-ga") from the tag to derive the version prefix.
#      e.g. "jdk-21.0.12.1-ga" → "jdk-21.0.12.1"
#           "jdk8u492-ga"       → "jdk8u492"
#   4. Find all upstream build tags at that commit with the version prefix,
#      sort by build number (after "+" for jdk9+, after "-b" for jdk8),
#      and pick the highest.
#      e.g. "jdk-21.0.12.1+7", "jdk-21.0.12.1+8" → "jdk-21.0.12.1+8"
#   5. Substitute that best upstream build tag for "{gaBuildTag}" in buildTagPattern to
#      get the exact mirror build tag name, and check it exists on monitorRepo.
#      e.g. buildTagPattern "{gaBuildTag}_adopt" → "jdk-21.0.12.1+8_adopt"
#           (the suffix convention is vendor-defined via buildTagPattern)
#
# Deduplication (have we already triggered for this scmRef?) is NOT handled
# here — that is the responsibility of the CI orchestration layer
# (Jenkinsfile.trigger), which queries Jenkins build history.
#
# Required env:
#   WORKSPACE                    — working directory
#   TARGET_DIR                   — directory to write trigger-result.json
#   TRIGGER_VERSION_CONFIG_FILE  — path to trigger-version-config.json
#                                  (written by TriggerScriptRunner)
#
# Optional env:
#   GITHUB_TOKEN   — PAT for authenticated git requests (rate-limit avoidance)
#   PIPELINE_ROOT  — root of ci-adoptium-pipelines checkout;
#                    falls back to WORKSPACE
#
# trigger-version-config.json fields:
#   monitorRepo      (required) — git repo to watch for GA tags; also the repo
#                                  searched for the mirror build tag
#   version          (required) — JDK version string, e.g. "jdk21"
#   gaTagPattern     (optional) — ERE regex to match GA tags;      default: ".*-ga$"
#   buildTagPattern  (optional) — mirror build tag name template; must contain
#                                  "{gaBuildTag}", which is replaced by the upstream
#                                  build tag. Not a regex — the result is
#                                  matched exactly. default: "{gaBuildTag}_adopt"
#
# Outputs $TARGET_DIR/trigger-result.json:
#   {
#     "detected":       true|false,
#     "shouldTrigger":  true|false,
#     "scmRef":         "<build tag at GA commit SHA, or empty>",
#     "releaseType":    "RELEASE",
#     "dedupBuildType": "NOT_ALREADY_BUILT"
#   }

set -euo pipefail

PIPELINE_LIB="${PIPELINE_ROOT:-${WORKSPACE}}/scripts/lib"
# shellcheck source=scripts/lib/logging-utils.sh
source "${PIPELINE_LIB}/logging-utils.sh"
# shellcheck source=scripts/lib/config-utils.sh
source "${PIPELINE_LIB}/config-utils.sh"

TRIGGER_UTILS="${PIPELINE_LIB}/python-runner.sh ${PIPELINE_LIB}/trigger-utils.py"

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
main() {
	log_section "detect-ga-tag — Start"

	require_env "WORKSPACE"
	require_env "TARGET_DIR"
	require_env "TRIGGER_VERSION_CONFIG_FILE"
	require_file "${TRIGGER_VERSION_CONFIG_FILE}"

	mkdir -p "${TARGET_DIR}"

	local cfg="${TRIGGER_VERSION_CONFIG_FILE}"

	local monitor_repo version
	monitor_repo=$(get_config_value "${cfg}" ".monitorRepo")
	version=$(get_config_value "${cfg}" ".version")

	# gaTagPattern — use config value or default to any -ga tag
	local ga_tag_pattern
	if ga_tag_pattern=$(get_config_value "${cfg}" ".gaTagPattern" 2>/dev/null) &&
		[ -n "${ga_tag_pattern}" ]; then
		log_info "Using configured gaTagPattern: ${ga_tag_pattern}"
	else
		ga_tag_pattern=".*-ga$"
		log_info "Using default gaTagPattern: ${ga_tag_pattern}"
	fi

	# buildTagPattern — exact mirror tag name template containing "{gaBuildTag}"
	local tag_placeholder='{gaBuildTag}'
	local build_tag_pattern
	if build_tag_pattern=$(get_config_value "${cfg}" ".buildTagPattern" 2>/dev/null) &&
		[ -n "${build_tag_pattern}" ]; then
		log_info "Using configured buildTagPattern: ${build_tag_pattern}"
	else
		build_tag_pattern="${tag_placeholder}_adopt"
		log_info "Using default buildTagPattern: ${build_tag_pattern}"
	fi

	if [[ "${build_tag_pattern}" != *"${tag_placeholder}"* ]]; then
		log_error "buildTagPattern '${build_tag_pattern}' must contain the '${tag_placeholder}' placeholder"
		return 1
	fi

	local publish_name_map
	publish_name_map=$(get_config_value "${cfg}" ".publishNameMap" 2>/dev/null || true)

	log_info "monitorRepo      : ${monitor_repo}"
	log_info "version          : ${version}"
	log_info "gaTagPattern     : ${ga_tag_pattern}"
	log_info "buildTagPattern  : ${build_tag_pattern}"
	[ -n "${publish_name_map}" ] && log_info "publishNameMap   : ${publish_name_map}"

	# Step 1 — find the latest GA tag on monitorRepo matching gaTagPattern
	log_info "Querying ${monitor_repo} for latest GA tag..."
	local latest_ga_tag
	latest_ga_tag=$(git ls-remote --sort=-v:refname --tags "${monitor_repo}" |
		grep -v '\^{}' |
		tr -s '\t ' ' ' | cut -d' ' -f2 | sed 's|refs/tags/||' |
		grep -E "${ga_tag_pattern}" |
		sort -V -r | head -1 | tr -d '\n') || true

	if [ -z "${latest_ga_tag}" ]; then
		log_warn "No GA tag found matching '${ga_tag_pattern}' on ${monitor_repo}"
		${TRIGGER_UTILS} write-trigger-result "${TARGET_DIR}" \
			"detected=false" "shouldTrigger=false" "scmRef=" \
			"releaseType=RELEASE" "dedupBuildType=NOT_ALREADY_BUILT"
		log_section "detect-ga-tag — Complete (no GA tag found)"
		return 0
	fi
	log_info "Latest GA tag: ${latest_ga_tag}"

	# Step 2 — resolve the commit SHA that the GA tag points at
	local ga_commit_sha
	ga_commit_sha=$(git ls-remote --tags "${monitor_repo}" "${latest_ga_tag}^{}" |
		tr -s '\t ' ' ' | cut -d' ' -f1 | tr -d '\n') || true

	if [ -z "${ga_commit_sha}" ]; then
		# Lightweight tag — try without the ^{} dereference
		ga_commit_sha=$(git ls-remote --tags "${monitor_repo}" "${latest_ga_tag}" |
			tr -s '\t ' ' ' | cut -d' ' -f1 | tr -d '\n') || true
	fi

	if [ -z "${ga_commit_sha}" ]; then
		log_error "Cannot resolve commit SHA for GA tag ${latest_ga_tag}"
		${TRIGGER_UTILS} write-trigger-result "${TARGET_DIR}" \
			"detected=false" "shouldTrigger=false" "scmRef=" \
			"releaseType=RELEASE" "dedupBuildType=NOT_ALREADY_BUILT"
		return 1
	fi
	log_info "GA tag commit SHA: ${ga_commit_sha}"

	# Step 3 — derive the version prefix from the GA tag (strip the "-ga" suffix)
	# e.g. "jdk-21.0.12.1-ga" → "jdk-21.0.12.1"
	#      "jdk8u492-ga"       → "jdk8u492"
	local version_prefix="${latest_ga_tag%-ga}"

	# Fetch all remote tags once — reused in 3a and 3c.
	log_info "Fetching all tags from ${monitor_repo}..."
	local all_remote_tags
	all_remote_tags=$(git ls-remote --tags "${monitor_repo}") || true

	# Step 3a — find upstream build tags at the GA commit SHA with the version prefix.
	# These are the numbered build tags (e.g. jdk-21.0.12.1+7, jdk-21.0.12.1+8,
	# or jdk8u492-b07, jdk8u492-b08) that share the GA commit.
	log_info "Looking for upstream build tags at ${ga_commit_sha} with prefix '${version_prefix}'..."

	# Collect tags at the GA commit: prefer annotated (^{}) derefs, fall back to lightweight.
	local tags_at_commit
	tags_at_commit=$(echo "${all_remote_tags}" |
		grep "${ga_commit_sha}" |
		grep '\^{}' |
		tr -s '\t ' ' ' | cut -d' ' -f2 | sed 's|refs/tags/||' | sed 's|\^{}||') || true

	if [ -z "${tags_at_commit}" ]; then
		tags_at_commit=$(echo "${all_remote_tags}" |
			grep "${ga_commit_sha}" |
			grep -v '\^{}' |
			tr -s '\t ' ' ' | cut -d' ' -f2 | sed 's|refs/tags/||') || true
	fi

	# Keep only tags that are the version prefix followed by "+" or "-b" and a
	# build number (e.g. jdk-21.0.12.1+8, jdk8u492-b08). Anchoring on the build
	# number excludes the -ga tag and any mirror tags with a suffix.
	local upstream_build_tags
	upstream_build_tags=$(printf '%s\n' "${tags_at_commit}" |
		grep -E "^${version_prefix}([+]|-b)[0-9]+$") || true

	if [ -z "${upstream_build_tags}" ]; then
		log_warn "No upstream build tags with prefix '${version_prefix}' found at GA commit ${ga_commit_sha}"
		log_warn "The upstream build tag may not have been applied yet"
		${TRIGGER_UTILS} write-trigger-result "${TARGET_DIR}" \
			"detected=false" "shouldTrigger=false" "scmRef=" \
			"releaseType=RELEASE" "dedupBuildType=NOT_ALREADY_BUILT"
		log_section "detect-ga-tag — Complete (no upstream build tag at GA commit yet)"
		return 0
	fi

	# Step 3b — pick the upstream build tag with the highest build number.
	# jdk9+: sort by integer after the last "+"  (jdk-21.0.12.1+8 > jdk-21.0.12.1+7)
	# jdk8:  sort by integer after "-b"           (jdk8u492-b08    > jdk8u492-b07)
	local best_upstream_tag
	if printf '%s\n' "${upstream_build_tags}" | grep -qE '[+][0-9]+$'; then
		best_upstream_tag=$(printf '%s\n' "${upstream_build_tags}" |
			awk -F'+' '{print $NF+0, $0}' |
			sort -k1,1 -n | tail -1 | cut -d' ' -f2-)
	else
		best_upstream_tag=$(printf '%s\n' "${upstream_build_tags}" |
			awk -F'-b' '{print $NF+0, $0}' |
			sort -k1,1 -n | tail -1 | cut -d' ' -f2-)
	fi
	log_info "Best upstream build tag: ${best_upstream_tag}"

	# Step 3c — substitute the best upstream build tag into buildTagPattern to
	# get the exact mirror build tag name, then check it exists in monitorRepo.
	# The naming convention (e.g. "_adopt" suffix) is vendor-defined via
	# buildTagPattern in trigger-version-config.json.
	local expected_mirror_tag="${build_tag_pattern//"${tag_placeholder}"/${best_upstream_tag}}"
	log_info "Looking for mirror build tag '${expected_mirror_tag}'..."
	local scm_ref=""
	if printf '%s\n' "${all_remote_tags}" |
		grep -v '\^{}' |
		tr -s '\t ' ' ' | cut -d' ' -f2 | sed 's|refs/tags/||' |
		grep -xF -- "${expected_mirror_tag}" >/dev/null; then
		scm_ref="${expected_mirror_tag}"
	fi

	if [ -z "${scm_ref}" ]; then
		log_warn "No mirror build tag '${expected_mirror_tag}' found for '${best_upstream_tag}'"
		log_warn "The mirror build tag may not have been applied yet"
		${TRIGGER_UTILS} write-trigger-result "${TARGET_DIR}" \
			"detected=false" "shouldTrigger=false" "scmRef=" \
			"releaseType=RELEASE" "dedupBuildType=NOT_ALREADY_BUILT"
		log_section "detect-ga-tag — Complete (no mirror build tag for ${best_upstream_tag} yet)"
		return 0
	fi
	log_info "Resolved scmRef: ${scm_ref}"

	local publish_name=""
	if [ -n "${publish_name_map}" ]; then
		publish_name=$(echo "${scm_ref}" | sed "${publish_name_map}")
		log_info "publishName      : ${publish_name}"
	fi

	local result_args=(
		"detected=true"
		"shouldTrigger=true"
		"scmRef=${scm_ref}"
		"releaseType=RELEASE"
		"dedupBuildType=NOT_ALREADY_BUILT"
	)
	if [ -n "${publish_name}" ]; then
		result_args+=("publishName=${publish_name}")
	fi

	${TRIGGER_UTILS} write-trigger-result "${TARGET_DIR}" "${result_args[@]}"

	log_info "trigger-result.json written to ${TARGET_DIR}"
	log_section "detect-ga-tag — Complete"
}

main "$@"

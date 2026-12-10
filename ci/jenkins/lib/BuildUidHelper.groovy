/*
Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

     https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/
/**
 * BUILD_UID Helper Functions
 *
 * Provides unique build tracking and stage result management that persists
 * across pipeline restarts.
 *
 * Usage in Jenkinsfile:
 *   def buildUidHelper = load 'ci/jenkins/lib/BuildUidHelper.groovy'
 *   buildUidHelper.initializeBuildContext('Stage Name')
 *   buildUidHelper.validatePrerequisites('Stage Name', ['Required', 'Stages'])
 *   buildUidHelper.recordStageResult('Stage Name', 'SUCCESS')
 */

/**
 * Parse stage results from serialized string format
 * @param resultsStr Serialized string in format "Stage1==SUCCESS||Stage2==FAILURE"
 * @return Map of stage names to their results
 */
@NonCPS
Map parseStageResults(String resultsStr) {
    if (!resultsStr) { return [:] }
    Map results = [:]
    resultsStr.split('\\|\\|').each { String entry ->
        String[] parts = entry.split('==', 2)
        if (parts.size() == 2) {
            results[parts[0]] = parts[1]
        }
    }
    return results
}

/**
 * Serialize stage results Map to string format
 * @param results Map of stage names to their results
 * @return Serialized string in format "Stage1==SUCCESS||Stage2==FAILURE"
 */
@NonCPS
String serializeStageResults(Map results) {
    return results.collect { k, v -> "${k}==${v}" }.join('||')
}

/**
 * Record the result of a stage execution
 * @param stageName Name of the stage
 * @param result Result status (SUCCESS/FAILURE/UNSTABLE/ABORTED)
 */
void recordStageResult(String stageName, String result) {
    echo "Recording stage result: ${stageName} = ${result}"

    // Load existing results
    Map existingResults = env.BUILD_STAGE_RESULTS ?
        parseStageResults(env.BUILD_STAGE_RESULTS) : [:]

    // Update with new result
    existingResults[stageName] = result

    // Serialize and save
    env.BUILD_STAGE_RESULTS = serializeStageResults(existingResults)

    echo "Updated BUILD_STAGE_RESULTS: ${env.BUILD_STAGE_RESULTS}"
}

/**
 * Validate that all required prerequisite stages completed successfully
 * @param currentStage Name of the current stage
 * @param requiredStages List of stage names that must have completed successfully
 * @throws Exception if any prerequisite failed or is missing
 */
void validatePrerequisites(String currentStage, List<String> requiredStages) {
    if (!requiredStages || requiredStages.empty) {
        echo "No prerequisites required for ${currentStage}"
        return
    }

    echo "Validating prerequisites for ${currentStage}: ${requiredStages}"

    Map stageResults = env.BUILD_STAGE_RESULTS ?
        parseStageResults(env.BUILD_STAGE_RESULTS) : [:]

    // Special case: If BUILD_STAGE_RESULTS is empty and we're not in Initialize stage,
    // this is likely a Rebuild of a restarted build. Fail with clear user error.
    if (stageResults.empty && currentStage != '010-initialize') {
        String errorMsg = """
╔════════════════════════════════════════════════════════════════════════════╗
║                              USER ERROR                                    ║
╚════════════════════════════════════════════════════════════════════════════╝

Cannot validate prerequisites for '${currentStage}' stage.

BUILD_STAGE_RESULTS is empty, which indicates this is a Rebuild of a
restarted build. When you Rebuild a build that was restarted from a stage,
Jenkins creates a new build without the stage completion history.

SOLUTION:
  Instead of using 'Rebuild', use 'Restart from Stage' to continue from
  where the original build left off. This preserves the stage completion
  history needed for prerequisite validation.

  OR

  Run a fresh build from the beginning (Initialize stage).
"""
        echo errorMsg
        error(errorMsg)
    }

    List missingStages = []
    List failedStages = []

    requiredStages.each { String requiredStage ->
        String result = stageResults[requiredStage]
        if (!result) {
            missingStages.add(requiredStage)
        } else if (result != 'SUCCESS') {
            failedStages.add("${requiredStage} (${result})")
        }
    }

    if (!missingStages.empty || !failedStages.empty) {
        String errorMsg = "Cannot run ${currentStage}:"
        if (!missingStages.empty) {
            errorMsg += "\n  Missing stages: ${missingStages.join(', ')}"
        }
        if (!failedStages.empty) {
            errorMsg += "\n  Failed stages: ${failedStages.join(', ')}"
        }
        echo errorMsg
        error(errorMsg)
    }

    echo "✅ All prerequisites validated for ${currentStage}"
}

/**
 * Extract GROUP_UID from a previous build via build description or buildVariables.
 * Uses only sandbox-safe RunWrapper properties (no rawBuild or getAction).
 * @param build The build RunWrapper to inspect
 * @return GROUP_UID string if found, null otherwise
 */
@NonCPS
String getGroupUidFromBuild(def build) {
    if (build == null) { return null }

    // 1. Extract from build description (standard across pipeline runs and 100% sandbox-safe)
    try {
        String desc = build.description
        if (desc) {
            def matcher = (desc =~ /GROUP_UID:\s*([^|\r\n<]+)/)
            if (matcher.find()) {
                String val = matcher.group(1)?.trim()
                if (val) { return val }
            }
        }
    } catch (Exception ignored) {
        // best-effort lookup; ignore failures
    }

    // 2. Try buildVariables (sandbox-safe RunWrapper property)
    try {
        String var = build.buildVariables?.get('GROUP_UID')
        if (var?.trim()) {
            return var.trim()
        }
    } catch (Exception ignored) {
        // best-effort lookup; ignore failures
    }

    return null
}

/**
 * Extract BUILD_UID from a previous build via build description or buildVariables.
 * Uses only sandbox-safe RunWrapper properties (no rawBuild or getAction).
 * @param build The build RunWrapper to inspect
 * @return BUILD_UID string if found, null otherwise
 */
@NonCPS
String getBuildUidFromBuild(def build) {
    if (build == null) { return null }

    // 1. Extract from build description (standard across pipeline runs and 100% sandbox-safe)
    try {
        String desc = build.description
        if (desc) {
            def matcher = (desc =~ /BUILD_UID:\s*([^|\r\n<\s]+)/)
            if (matcher.find()) {
                String val = matcher.group(1)?.trim()
                if (val) { return val }
            }
        }
    } catch (Exception ignored) {
        // best-effort lookup; ignore failures
    }

    // 2. Try buildVariables (sandbox-safe RunWrapper property)
    try {
        String var = build.buildVariables?.get('BUILD_UID')
        if (var?.trim()) {
            return var.trim()
        }
    } catch (Exception ignored) {
        // best-effort lookup; ignore failures
    }

    return null
}

/**
 * Find a previous build of the current job that used the given GROUP_UID parameter,
 * excluding builds that are part of the same restart chain (matching currentBuildUid).
 *
 * @param targetGroupUid The GROUP_UID to search for
 * @param currentBuildUid The BUILD_UID of the current build
 * @return The conflicting previous build RunWrapper, or null if no conflict found
 */
@NonCPS
Object findPreviousBuildWithGroupUid(String targetGroupUid, String currentBuildUid = null) {
    if (!targetGroupUid) { return null }

    try {
        def checkBuild = currentBuild.previousBuild
        while (checkBuild != null) {
            String prevGroupUid = getGroupUidFromBuild(checkBuild)
            if (prevGroupUid && prevGroupUid == targetGroupUid) {
                // If currentBuildUid is present and matches the previous build's BUILD_UID,
                // this is a "Restart from Stage", so skip it.
                if (currentBuildUid) {
                    String prevBuildUid = getBuildUidFromBuild(checkBuild)
                    if (prevBuildUid && prevBuildUid == currentBuildUid) {
                        checkBuild = checkBuild.previousBuild
                        continue
                    }
                }
                return checkBuild
            }
            checkBuild = checkBuild.previousBuild
        }
    } catch (Exception ignored) {
        // best-effort lookup; ignore failures
    }

    return null
}

/**
 * Validate that GROUP_UID is unique across all previous builds of this job.
 * If a duplicate is found (and not part of the same restart chain), fails the build
 * with a clear error and actionable instructions.
 *
 * @param groupUid The GROUP_UID to validate
 * @param currentBuildUid The BUILD_UID of the current build
 * @throws Exception if GROUP_UID is not unique
 */
void validateGroupUidUniqueness(String groupUid, String currentBuildUid = null) {
    if (!groupUid) { return }

    def duplicateBuild = findPreviousBuildWithGroupUid(groupUid, currentBuildUid)
    if (duplicateBuild != null) {
        String errorMsg = """
╔════════════════════════════════════════════════════════════════════════════╗
║                   DUPLICATE GROUP_UID ERROR / WARNING                      ║
╚════════════════════════════════════════════════════════════════════════════╝

GROUP_UID '${groupUid}' is not unique. It was already used in previous build #${duplicateBuild.number}.

REASON:
  The GROUP_UID parameter must be unique for each job run. When a previous
  build fails and 'Rebuild' is used instead of 'Restart from Stage', Jenkins
  copies the parameters from the previous build without changing the GROUP_UID.

ACTION TO TAKE:
  1. If you intended to resume the failed build from where it left off:
     Use 'Restart from Stage' on build #${duplicateBuild.number} instead of 'Rebuild'.
     'Restart from Stage' preserves the build context and stage completion history.

  2. If you specifically intended to run a new build ('Rebuild'):
     You must update the GROUP_UID parameter to a unique value
     (or leave the GROUP_UID parameter blank to auto-generate a unique ID).
"""
        echo errorMsg
        error(errorMsg)
    }

    echo "✅ GROUP_UID uniqueness validated: ${groupUid}"
}

/**
 * Initialize BUILD_UID and load existing stage results
 * Call this at the start of each stage
 * @param stageName Name of the current stage
 */
void initializeBuildContext(String stageName) {
    echo "Initializing build context for ${stageName}"

    // Generate or reuse BUILD_UID
    if (env.BUILD_UID) {
        echo "Reusing existing BUILD_UID: ${env.BUILD_UID}"
    } else {
        String timestamp = new Date().format('yyyyMMdd-HHmmss')
        String random = UUID.randomUUID().toString().take(8)
        env.BUILD_UID = "build-${timestamp}-${random}"
        echo "Generated new BUILD_UID: ${env.BUILD_UID}"
    }

    // Resolve GROUP_UID: use param if supplied, reuse env if already set, else auto-generate
    if (env.GROUP_UID) {
        echo "Reusing existing GROUP_UID: ${env.GROUP_UID}"
    } else {
        String supplied = params?.GROUP_UID?.trim()
        if (supplied) {
            env.GROUP_UID = supplied
            echo "Using supplied GROUP_UID: ${env.GROUP_UID}"
        } else {
            final int UID_LENGTH = 8
            String timestamp = new Date().format('yyyyMMdd-HHmmss')
            String random = UUID.randomUUID().toString().take(UID_LENGTH)
            env.GROUP_UID = "group-${timestamp}-${random}"
            echo "Generated new GROUP_UID: ${env.GROUP_UID}"
        }
    }

    // Validate GROUP_UID uniqueness across previous builds
    validateGroupUidUniqueness(env.GROUP_UID, env.BUILD_UID)

    // Set initial identity in build description early so any failure records identity
    try {
        if (!currentBuild.description || !currentBuild.description.contains('GROUP_UID:')) {
            currentBuild.description = "BUILD_UID: ${env.BUILD_UID} | GROUP_UID: ${env.GROUP_UID}"
        }
    } catch (Exception ignored) {
        // best-effort lookup; ignore failures
    }

    // Load existing stage results if available
    if (env.BUILD_STAGE_RESULTS) {
        Map results = parseStageResults(env.BUILD_STAGE_RESULTS)
        echo "Loaded ${results.size()} previous stage results"
        results.each { String stage, String result ->
            echo "  ${stage}: ${result}"
        }
    } else {
        echo 'No previous stage results found (first run)'
        env.BUILD_STAGE_RESULTS = ''
    }
}

/**
 * Create post blocks for a stage to record results
 * This is a helper to generate the post block code
 * @param stageName Name of the stage
 * @return Map with post block closures
 */
Map createPostBlocks(String stageName) {
    return [
        success: {
            script {
                recordStageResult(stageName, 'SUCCESS')
            }
        },
        unstable: {
            script {
                recordStageResult(stageName, 'UNSTABLE')
            }
        },
        failure: {
            script {
                recordStageResult(stageName, 'FAILURE')
            }
        },
        aborted: {
            script {
                recordStageResult(stageName, 'ABORTED')
            }
        }
    ]
}

// Return this object to make functions available
return this

// Made with Bob

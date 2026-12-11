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
 * PipelineHelper — stage lifecycle functions for Jenkinsfile.declarative.
 *
 * Loaded with:
 *   def pipelineHelper = load('ci/jenkins/lib/PipelineHelper.groovy')
 *
 * This file is a CpsScript. All pipeline steps (echo, sh, cleanWs, checkout,
 * copyArtifacts, env, params, currentBuild, load, etc.) are called directly —
 * no 'steps.' prefix, no init(this) delegation.
 *
 * Public API:
 *   initializeStage(stageName, prerequisites=[], artifactFilter='pipeline-config.json')
 *     → cleans workspace, checks out repos, initialises BUILD_UID, validates
 *       prerequisites, copies artifacts into WORKSPACE root; returns parsed config Map (or [:] for Initialize)
 *
 *   finalizeStage(stageName)
 *     → optional cleanWs + completion log
 *
 *   executeStageWithTracking(stageName, body)
 *     → runs body closure; records SUCCESS/FAILURE/ABORTED in BUILD_STAGE_RESULTS
 *
 *   ensureBuildDescriptionSet(config)
 *     → sets currentBuild.displayName and .description from config + BUILD_UID
 */

@groovy.transform.Field def buildUidHelper = null // Lazy-loaded by initializeStage(); explicit null initialises the Binding entry

/**
 * Return configured stage timeout in minutes from env.COLLATED_STAGE_TIMEOUTS, or 0 if none.
 */
int getStageTimeout(String stageName) {
    String timeoutJson = env.COLLATED_STAGE_TIMEOUTS
    if (!timeoutJson) { return 0 }
    try {
        Map timeoutMap = new groovy.json.JsonSlurper().parseText(timeoutJson)
        return (timeoutMap[stageName] ?: 0) as int
    } catch (Exception e) {
        return 0
    }
}

/**
 * Execute a stage body with automatic result tracking via BuildUidHelper and optional timeout.
 */
void executeStageWithTracking(String stageName, Closure body) {
    int timeoutMins = getStageTimeout(stageName)
    Closure trackedBody = {
        try {
            body()
            buildUidHelper.recordStageResult(stageName, 'SUCCESS')
        } catch (org.jenkinsci.plugins.workflow.steps.FlowInterruptedException e) {
            buildUidHelper.recordStageResult(stageName, 'ABORTED')
            throw e
        } catch (Exception e) {
            String result = currentBuild.result ?: 'FAILURE'
            buildUidHelper.recordStageResult(stageName, result)
            throw e
        }
    }

    if (timeoutMins > 0) {
        echo "Enforcing stage timeout for '${stageName}': ${timeoutMins} minute(s)"
        timeout(time: timeoutMins, unit: 'MINUTES') {
            trackedBody()
        }
    } else {
        trackedBody()
    }
}

/**
 * Common stage initialization: workspace cleanup, checkout, config-repo,
 * BUILD_UID setup, prerequisite validation, and artifact retrieval.
 *
 * Returns the parsed pipeline-config.json for non-Initialize stages,
 * or an empty map for the Initialize stage.
 */
Map initializeStage(String stageName, List<String> prerequisites = [], String artifactFilter = null) {
    echo "=== ${stageName} ==="

    // Pre-cleanup: Always clean workspace for restartability
    cleanWs()

    // Checkout ci-adoptium-pipelines repository
    checkout scm

    // Checkout config repo (vendor-scripts, configurations, adoptium_pipeline_config.json)
    if (params.CONFIG_REPO_URL) {
        dir('config-repo') {
            checkout([
                $class: 'GitSCM',
                branches: [[name: "*/${params.CONFIG_REPO_BRANCH}"]],
                userRemoteConfigs: [[
                    url: params.CONFIG_REPO_URL,
                    credentialsId: params.CONFIG_REPO_CREDENTIALS_ID ?: ''
                ]],
                extensions: [
                    [$class: 'SparseCheckoutPaths',
                     sparseCheckoutPaths: [
                         [path: 'configurations/*'],
                         [path: 'vendor-scripts/*'],
                         [path: 'vendor_stage_params.json'],
                         [path: 'adoptium_pipeline_config.json'],
                         [path: 'jenkins_job_config.json'],
                         [path: 'jenkins_credential_config.json']
                     ]]
                ]
            ])
        }
        // CONFIG_REPO_ROOT is the path to the checked-out config repository.
        // Set for all CIs (Jenkins + local runner) so vendor scripts can locate
        // vendor-constants.properties and vendor-scripts/ at a stable path.
        env.CONFIG_REPO_ROOT = "${env.WORKSPACE}/config-repo"
    }

    // Lazy-load BuildUidHelper (only once, persists across stages via the field)
    if (buildUidHelper == null) {
        echo 'Loading BuildUidHelper library...'
        buildUidHelper = load('ci/jenkins/lib/BuildUidHelper.groovy')
    }

    // Initialize BUILD_UID and build context
    buildUidHelper.initializeBuildContext(stageName)

    // Validate prerequisites (skip for Initialize stage)
    if (stageName != '010-initialize') {
        buildUidHelper.validatePrerequisites(stageName, prerequisites)
    }

    // Retrieve artifacts into WORKSPACE root (skip for Initialize stage)
    if (stageName != '010-initialize') {
        // Resolve artifactFilter: combine pipeline-config.json with stage's stageInputArtifacts.
        // Patterns are relative to the Jenkins artifact store root (i.e. relative to TARGET_DIR
        // of the producing stage) — no subfolder prefix is applied.
        String effectiveFilter = artifactFilter
        if (!effectiveFilter) {
            List inputArtifacts = _resolveInputArtifacts(stageName)
            List filterParts = ['pipeline-config.json']
            inputArtifacts.each { String pattern -> filterParts << pattern }
            effectiveFilter = filterParts.join(',')
        }

        // Use currentBuild.number rather than env.BUILD_NUMBER. On a
        // "Restart from Stage" Jenkins restores env vars from the prior build,
        // so env.BUILD_NUMBER holds the original build number. currentBuild.number
        // is always the authoritative number for the currently-executing build.
        // Jenkins automatically copies artifacts from the previous build into
        // the restart build's artifact store, so specific(currentBuild.number)
        // always resolves correctly for both normal runs and restarts.
        String buildNumber = "${currentBuild.number}"
        try {
            copyArtifacts(
                projectName: env.JOB_NAME,
                selector: specific(buildNumber),
                filter: effectiveFilter,
                target: '.',
                optional: false,
                fingerprintArtifacts: true
            )
            echo "✅ Successfully copied artifacts from build #${buildNumber}: ${effectiveFilter}"
        } catch (Exception e) {
            error("Failed to copy artifacts '${effectiveFilter}' from build #${buildNumber}: ${e.message}")
        }
    }

    // Return config for convenience (empty for Initialize stage)
    if (stageName == '010-initialize') {
        return [:]
    }
    env.INPUT_ARTIFACTS_DIR = "${env.WORKSPACE}"
    env.CONFIG_FILE         = "${env.WORKSPACE}/pipeline-config.json"

    Map config = readJSON(file: env.CONFIG_FILE)
    ensureBuildDescriptionSet(config)
    return config
}

/**
 * Resolve stageInputArtifacts for a stage from collated-stage-params.json.
 */
@NonCPS
private List _resolveInputArtifacts(String stageName) {
    if (env.COLLATED_STAGE_INPUT_ARTIFACTS) {
        try {
            Map inputMap = new groovy.json.JsonSlurper().parseText(env.COLLATED_STAGE_INPUT_ARTIFACTS)
            if (inputMap.containsKey(stageName)) {
                List rawList = (List) inputMap[stageName]
                return rawList.collect { String pat -> _substituteEnvVars(pat) }
            }
        } catch (Exception ignored) {
        }
    }
    return []
}

/**
 * Expand ${VAR} and $VAR variable references from environment variables.
 */
@NonCPS
private String _substituteEnvVars(String pattern) {
    if (!pattern) { return pattern }
    String result = pattern.replaceAll(/\$\{([A-Za-z_][A-Za-z0-9_]*)\}/) { _, name ->
        env.getProperty(name) != null ? env.getProperty(name) : (env[name] != null ? env[name] : "\${${name}}")
    }
    result = result.replaceAll(/(?<!\\)\$([A-Za-z_][A-Za-z0-9_]*)/) { _, name ->
        env.getProperty(name) != null ? env.getProperty(name) : (env[name] != null ? env[name] : "\$${name}")
    }
    return result
}

/**
 * Common stage finalization: post-cleanup and completion message.
 */
void finalizeStage(String stageName) {
    if (params.CLEAN_WORKSPACE_AFTER_STAGE) {
        cleanWs()
    }
    echo "=== ${stageName} Complete ==="
    echo "BUILD_UID: ${env.BUILD_UID}"
}

/**
 * Set build display name and description from config + BUILD_UID.
 */
void ensureBuildDescriptionSet(Map config) {
    if (config == null || config.empty) {
        error('ensureBuildDescriptionSet() requires a valid config object')
    }

    String displayName = "#${currentBuild.number} - ${config.buildConfig.JAVA_TO_BUILD} ${config.buildConfig.VARIANT} ${config.buildConfig.TARGET_OS}-${config.buildConfig.ARCHITECTURE}"
    if (params.SCM_REF) {
        displayName += " @ ${params.SCM_REF}"
    }
    if (params.RELEASE_TYPE && params.RELEASE_TYPE != 'NIGHTLY') {
        displayName += " [${params.RELEASE_TYPE}]"
    }

    String restartPrefix = ''
    boolean isRestart = env.BUILD_UID && env.BUILD_UID != '' && currentBuild.number > 1
    if (isRestart) {
        int originalBuildNumber = currentBuild.number
        def checkBuild = currentBuild.previousBuild
        while (checkBuild != null) {
            try {
                String prevBuildUid = checkBuild.buildVariables?.get('BUILD_UID')
                if (!prevBuildUid && buildUidHelper != null) {
                    prevBuildUid = buildUidHelper.getBuildUidFromBuild(checkBuild)
                }
                if (prevBuildUid == env.BUILD_UID) {
                    originalBuildNumber = checkBuild.number
                    checkBuild = checkBuild.previousBuild
                } else {
                    break
                }
            } catch (Exception e) {
                break
            }
        }
        if (originalBuildNumber != currentBuild.number) {
            restartPrefix = _restartPrefix("${originalBuildNumber}")
        }
    }

    String identity = restartPrefix + _identityCore("${env.BUILD_UID}", "${env.GROUP_UID}")

    if (currentBuild.displayName != displayName) {
        currentBuild.displayName = displayName
        echo "Build Display Name: ${displayName}"
    }

    // Preserve any text added by stages or vendor scripts (e.g. downstream job links).
    // Only the identity segment is managed here.
    String description = _mergeBuildDescription(currentBuild.description ?: '', identity)
    if (currentBuild.description != description) {
        currentBuild.description = description
        echo "Build Description: ${description}"
    }
    echo "Build UID: ${env.BUILD_UID}"
}

// ── Build description identity segment ──────────────────────────────────────
// The segment format is defined ONLY by _restartPrefix() and _identityCore().
// The pattern used to locate an existing segment is generated from those same
// templates (see _identityPattern), so changing the format here cannot leave
// the matcher out of sync and cause the segment to be appended repeatedly.

/** Optional leading segment for restarted builds. */
@NonCPS
private String _restartPrefix(String originalBuildNumber) {
    return "Restart of #${originalBuildNumber} | ".toString()
}

/** Eye-catcher segment: always present in the description. */
@NonCPS
private String _identityCore(String buildUid, String groupUid) {
    return "BUILD_UID: ${buildUid} | GROUP_UID: ${groupUid}".toString()
}

/**
 * Build a regex matching the identity segment by rendering the templates with a
 * placeholder value and turning each placeholder into a "any value" wildcard.
 */
@NonCPS
private String _identityPattern() {
    String ph = '\u0001'
    Closure toRegex = { String template ->
        template.split(ph, -1).collect { String lit -> java.util.regex.Pattern.quote(lit) }.join('[^|<\\s]*')
    }
    return '(?:' + toRegex(_restartPrefix(ph)) + ')?' + toRegex(_identityCore(ph, ph))
}

/**
 * Merge the identity segment into an existing build description.
 *   - existing empty          → identity only
 *   - segment found           → replaced in place, surrounding text untouched
 *   - segment not found       → identity prepended, existing text kept
 */
@NonCPS
private String _mergeBuildDescription(String existing, String identity) {
    if (!existing) {
        return identity
    }
    java.util.regex.Matcher m = (existing =~ _identityPattern())
    if (m.find()) {
        return existing.substring(0, m.start()) + identity + existing.substring(m.end())
    }
    return existing.startsWith('<br>') ? identity + existing : identity + '<br>' + existing
}

return this

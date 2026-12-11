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
 * Trigger Pipeline — Layer 1b CI orchestration for all trigger types.
 *
 * One instance of this job is generated per deployment by the seed job
 * (seed_job_dsl.groovy), scoped to that deployment's trigger types and folder.
 *
 * Job Name pattern:
 *   <pipelineBaseFolder>/<deployment.folder>/Triggers/Trigger_<type>
 *
 * Parameters (baked in at seed time — do not edit manually):
 *   DEPLOYMENT_NAME          — deployment name from jenkins_job_config.json deployments[]
 *   TRIGGER_TYPE             — trigger type stem, e.g. 'detect-ga-tag'
 *   TRIGGER_VERSIONS_JSON    — JSON array of enabled version configs for this trigger type
 *   PIPELINE_BASE_FOLDER     — Jenkins root folder under which all generated jobs live,
 *                              e.g. "pipeline-sandbox". Empty string means Jenkins
 *                              root. Used to reseed the correct deployment folder and to
 *                              locate launch jobs at PIPELINE_BASE_FOLDER/<deployment>/
 *                              Build_openjdk_launchers.
 *   CONFIG_REPO_URL          — vendor config repo URL
 *   CONFIG_REPO_BRANCH       — vendor config repo branch
 *   CONFIG_REPO_CREDENTIALS_ID — Jenkins credential ID for config repo (optional)
 *   DEFAULT_PARAMETERS_JSON  — JSON object of default parameters for this deployment
 *                              (deployment.jobConfiguration.defaultParameters, baked in at seed time)
 *
 * Trigger Result JSON Interface Contract:
 *   All trigger scripts must return a JSON result containing:
 *     shouldTrigger  (boolean) — [REQUIRED] true if the trigger conditions are met (backward compatible with 'detected')
 *     dedupBuildType (string)  — [REQUIRED] deduplication policy to apply. One of:
 *                                  'NONE' — immediately trigger without Jenkins history checks
 *                                  'NOT_ALREADY_BUILT' — perform Jenkins build history checks
 *     scmRef         (string)  — [OPTIONAL] target SCM reference to build (branch or tag);
 *                                  defaults to default branch HEAD. [REQUIRED when dedupBuildType is NOT_ALREADY_BUILT]
 *     publishName    (string)  — [OPTIONAL] build/publish name override (passed as OVERRIDE_PUBLISH_NAME)
 *     releaseType    (string)  — [OPTIONAL] RELEASE_TYPE, e.g. "WEEKLY" or "RELEASE" (defaults to "NIGHTLY")
 */

import groovy.json.JsonSlurper

// ---------------------------------------------------------------------------
// suppressTestingConditions evaluation
// ---------------------------------------------------------------------------

/**
 * Return a UTC Calendar set to midnight (start-of-day) of the given calendar.
 * Uses only sandbox-safe java.util.Calendar operations.
 */
Calendar _utcMidnight(Calendar cal) {
    cal.set(Calendar.HOUR_OF_DAY, 0)
    cal.set(Calendar.MINUTE, 0)
    cal.set(Calendar.SECOND, 0)
    cal.set(Calendar.MILLISECOND, 0)
    return cal
}

/**
 * Resolve a named window event to [windowStartMs, windowEndMs] epoch-millis pair.
 *
 * Built-in event names:
 *   OPENJDK_RELEASE_DAY — the 3rd Tuesday of the current UTC month.
 *
 * Returns null if the event name is unrecognised (logs a warning; testing
 * is NOT suppressed for unknown events to avoid accidentally blocking builds).
 */
List resolveEventWindow(String eventName, int daysBefore, int daysAfter) {
    // Use Calendar (UTC) — fully sandbox-safe; java.time APIs are sandbox-blocked.
    Calendar eventDay

    switch (eventName) {
        case 'OPENJDK_RELEASE_DAY':
            // 3rd Tuesday of the current month
            eventDay = Calendar.getInstance(TimeZone.getTimeZone('UTC'))
            eventDay.set(Calendar.DAY_OF_MONTH, 1)
            _utcMidnight(eventDay)
            // Advance to first Tuesday, then add 14 days for the 3rd Tuesday
            while (eventDay.get(Calendar.DAY_OF_WEEK) != Calendar.TUESDAY) {
                eventDay.add(Calendar.DAY_OF_MONTH, 1)
            }
            eventDay.add(Calendar.DAY_OF_MONTH, 14)
            break
        default:
            echo "⚠️  Unknown suppressTestingConditions event '${eventName}' — ignoring window, testing NOT suppressed"
            return []
    }

    Calendar windowStart = eventDay.clone() as Calendar
    windowStart.add(Calendar.DAY_OF_MONTH, -daysBefore)
    _utcMidnight(windowStart)

    Calendar windowEnd = eventDay.clone() as Calendar
    windowEnd.add(Calendar.DAY_OF_MONTH, daysAfter + 1)
    _utcMidnight(windowEnd)

    echo "Event '${eventName}': ${eventDay.format('yyyy-MM-dd')} | Window: ${windowStart.format('yyyy-MM-dd')} to ${windowEnd.format('yyyy-MM-dd')} (exclusive) (daysBefore=${daysBefore}, daysAfter=${daysAfter})"
    return [windowStart.getTimeInMillis(), windowEnd.getTimeInMillis()]
}

/** Return the keys of 'map' that are not in 'allowed' (sandbox-safe, no closures). */
List _unknownKeys(Map map, List allowed) {
    List unknown = []
    for (Object key in map.keySet()) {
        if (!(key in allowed)) { unknown << key }
    }
    return unknown
}

/**
 * Evaluate a single suppression "match" block against the effective params.
 *
 *   {
 *     "params": { "RELEASE_TYPE": "WEEKLY", "PLATFORMS": "regex:^x64" },  // optional, ANDed
 *     "window": { "event": "OPENJDK_RELEASE_DAY", "daysBefore": 0, "daysAfter": 7 }  // optional
 *   }
 *
 * All specified parts must match (params AND window).  An empty or absent
 * block matches unconditionally.  A param that is not present in
 * effectiveParams never matches.  Param values are compared case-insensitively,
 * or as an unanchored regex when prefixed with "regex:".  An unknown window
 * event never matches (fail safe).
 */
boolean suppressionMatches(Map match, Map effectiveParams, long nowMs) {
    Map params = (match.params ?: [:]) as Map
    for (Object name in params.keySet()) {
        String actual = effectiveParams[name]
        if (actual == null) { return false }
        String expected = params[name]?.toString() ?: ''
        boolean paramMatch
        if (expected.startsWith('regex:')) {
            paramMatch = (actual =~ expected.substring('regex:'.length())).find()
        } else {
            paramMatch = actual.equalsIgnoreCase(expected)
        }
        if (!paramMatch) { return false }
    }

    Map window = match.window as Map
    if (window) {
        List windowRange = resolveEventWindow(
            window.event as String ?: '',
            (window.daysBefore ?: 0) as int,
            (window.daysAfter  ?: 0) as int)
        if (!windowRange) { return false }
        boolean inWindow = nowMs >= (windowRange[0] as long) && nowMs < (windowRange[1] as long)
        Calendar nowCal = Calendar.getInstance(TimeZone.getTimeZone('UTC'))
        nowCal.timeInMillis = nowMs
        echo "Window check: now=${nowCal.format('yyyy-MM-dd')} | inWindow=${inWindow}"
        return inWindow
    }

    return true
}

/**
 * Evaluate suppressTestingConditions from versionConfig and return the single
 * resulting suppression action: 'TESTS', 'TCK' or '' (none).
 *
 * suppressTestingConditions is a list of entries, each of the form:
 *   {
 *     "match":    { "params": {...}, "window": {...} },   // optional — see suppressionMatches()
 *     "suppress": "TESTS" | "TCK"                         // required action
 *   }
 *
 * Every entry is evaluated independently.  Each entry whose "match" matches
 * contributes its "suppress" action.  The contributed actions are then combined
 * with OR, where TESTS trumps TCK:
 *   TESTS — RUN_TESTS=false  (skips both 140-aqa-tests and 150-tck-tests)
 *   TCK   — ENABLE_TCK=false (skips only 150-tck-tests)
 *
 * Malformed entries (unknown keys, missing/unknown "suppress") are ignored with
 * a warning and suppress nothing.
 */
String evaluateSuppression(Map versionConfig, Map effectiveParams) {
    List entries = versionConfig.suppressTestingConditions ?: []
    long nowMs = Calendar.getInstance(TimeZone.getTimeZone('UTC')).getTimeInMillis()
    boolean suppressTests = false
    boolean suppressTck   = false

    for (int i = 0; i < entries.size(); i++) {
        Object raw = entries[i]
        if (!(raw instanceof Map)) {
            echo "⚠️  suppressTestingConditions[${i}] is not an object — ignoring"
            continue
        }
        Map entry = raw as Map
        List badKeys = _unknownKeys(entry, ['match', 'suppress'])
        if (badKeys) {
            echo "⚠️  suppressTestingConditions[${i}] has unknown keys ${badKeys} (allowed: match, suppress) — ignoring"
            continue
        }
        String action = entry.suppress?.toString()?.toUpperCase()
        if (!(action in ['TESTS', 'TCK'])) {
            echo "⚠️  suppressTestingConditions[${i}] has missing/unknown 'suppress' '${entry.suppress}' (allowed: TESTS, TCK) — ignoring"
            continue
        }
        Object rawMatch = entry.match ?: [:]
        if (!(rawMatch instanceof Map)) {
            echo "⚠️  suppressTestingConditions[${i}].match is not an object — ignoring"
            continue
        }
        Map match = rawMatch as Map
        List badMatchKeys = _unknownKeys(match, ['params', 'window'])
        if (badMatchKeys) {
            echo "⚠️  suppressTestingConditions[${i}].match has unknown keys ${badMatchKeys} (allowed: params, window) — ignoring"
            continue
        }

        if (suppressionMatches(match, effectiveParams, nowMs)) {
            echo "⚠️  suppressTestingConditions[${i}] matched — action: suppress ${action}"
            if (action == 'TESTS') { suppressTests = true } else { suppressTck = true }
        }
    }

    return suppressTests ? 'TESTS' : (suppressTck ? 'TCK' : '')
}

// ---------------------------------------------------------------------------
// Jenkins build history dedup
// ---------------------------------------------------------------------------

/**
 * Query Jenkins build history for the given launch job to check whether a
 * build with the given SCM_REF parameter already exists or is running.
 *
 * Returns one of: 'IN_PROGRESS', 'ALREADY_BUILT', 'NOT_FOUND'
 *   IN_PROGRESS   — a build for this SCM_REF is currently running
 *   ALREADY_BUILT — a completed build exists (any result: SUCCESS, UNSTABLE,
 *                   FAILURE, ABORTED, etc.) — do not re-trigger
 *   NOT_FOUND     — no build for this SCM_REF in history — safe to trigger
 * Throws a pipeline error on any API failure — never fails open.
 *
 * Requires JENKINS_API_USER and JENKINS_API_TOKEN in the environment
 * (injected via withCredentials by the caller).
 */
String checkExistingBuildForScmRef(String launchJobPath, String scmRef) {
    String jobUrlSegment = launchJobPath.split('/').collect { "job/${it}" }.join('/')
    String apiUrl = "${env.JENKINS_URL?.replaceAll('/+$', '')}/${jobUrlSegment}" +
        '/api/json?tree=builds[number,building,result,actions[parameters[name,value]]]'

    String response = ''
    try {
        response = sh(
            script: """curl -gf --user "\${JENKINS_API_USER}:\${JENKINS_API_TOKEN}" '${apiUrl}'""",
            returnStdout: true
        ).trim()
    } catch (Exception e) {
        error "Jenkins API request failed for ${apiUrl}: ${e.message} — " +
            "cannot safely determine dedup status, refusing to trigger."
    }

    if (!response) {
        error "Jenkins API returned an empty response for ${apiUrl} — " +
            "cannot safely determine dedup status, refusing to trigger."
    }

    List builds = new JsonSlurper().parseText(response).builds ?: []
    for (Map build in builds) {
        Map buildParams = [:]
        (build.actions ?: []).each { Map action ->
            (action.parameters ?: []).each { Map p -> buildParams[p.name] = p.value }
        }
        if (buildParams['SCM_REF'] == scmRef) {
            String buildUrl = "${env.JENKINS_URL?.replaceAll('/+$', '')}/${jobUrlSegment}/${build.number}/"
            if (build.building == true) {
                echo "→ Found IN_PROGRESS build #${build.number} for SCM_REF=${scmRef}: ${buildUrl}"
                return 'IN_PROGRESS'
            }
            if (build.building != true && build.result != null) {
                echo "→ Found ALREADY_BUILT build #${build.number} (${build.result}) for SCM_REF=${scmRef}: ${buildUrl}"
                return 'ALREADY_BUILT'
            }
        }
    }
    echo "→ No existing build for SCM_REF=${scmRef} on ${launchJobPath}"
    return 'NOT_FOUND'
}

// ---------------------------------------------------------------------------
// Launch job trigger
// ---------------------------------------------------------------------------

/**
 * Read an optional list-of-platform-names field ('platforms' or
 * 'exclude_platforms') from a trigger_config.json version entry.
 * Absent → empty list.  Errors if it is not a list of non-blank strings.
 */
List platformList(Map versionConfig, String field) {
    Object raw = versionConfig[field]
    if (raw == null) { return [] }
    if (!(raw instanceof List)) {
        error "trigger_config.json: '${field}' for ${versionConfig.version} must be a list of platform names, got: ${raw}"
    }
    List names = []
    for (Object p in (raw as List)) {
        String name = p?.toString()?.trim()
        if (!name) {
            error "trigger_config.json: '${field}' for ${versionConfig.version} contains an empty entry"
        }
        names << name
    }
    return names
}

/**
 * Return the active platforms for a version, resolved exactly as
 * Jenkinsfile.launch does ('Fetch Configuration'): targetConfigurations
 * filtered to keys present in buildConfigurations, or every
 * buildConfigurations key when targetConfigurations is absent.
 * Reads configurations/jdk<N>_pipeline_config.json from the checked-out
 * config-repo.
 */
List availablePlatforms(String jdkVersion) {
    String vnum       = jdkVersion.replaceAll(/[^\d]/, '')
    String configFile = "config-repo/configurations/jdk${vnum}_pipeline_config.json"
    if (!fileExists(configFile)) {
        error "Cannot resolve 'exclude_platforms' for ${jdkVersion}: ${configFile} not found"
    }
    Map parsed      = new JsonSlurper().parseText(readFile(configFile)) as Map
    List targetList = parsed.targetConfigurations as List
    List allKeys    = (parsed.buildConfigurations?.keySet() as List) ?: []
    List active     = []
    if (targetList != null) {
        for (Object p in targetList) { if (allKeys.contains(p)) { active << p.toString() } }
    } else {
        for (Object p in allKeys) { active << p.toString() }
    }
    return active
}

/**
 * Resolve the PLATFORMS value to send to the launch job from the optional
 * "platforms" and "exclude_platforms" lists in the version's
 * trigger_config.json entry.
 *
 *   launched = (platforms, or every active platform when absent/empty)
 *              minus exclude_platforms
 *
 * Neither set (or both empty) → 'all'.  Otherwise a comma-separated string.
 * When only 'platforms' is given it is passed through unchanged (the launch job
 * validates the names against targetConfigurations).  'exclude_platforms'
 * requires the active platform list, so it is read from the config repo.
 * Excluded names that are not active platforms are ignored with a warning;
 * an empty result is an error.
 */
String resolvePlatforms(Map versionConfig) {
    List include = platformList(versionConfig, 'platforms')
    List exclude = platformList(versionConfig, 'exclude_platforms')
    if (!exclude) {
        return include ? include.join(',') : 'all'
    }

    List available = availablePlatforms(versionConfig.version as String)
    List unknown   = []
    for (Object e in exclude) { if (!available.contains(e)) { unknown << e } }
    if (unknown) {
        echo "⚠️  ${versionConfig.version}: exclude_platforms entries not in active platforms ${available} — ignoring: ${unknown}"
    }

    List base = include ?: available
    List result = []
    for (Object p in base) { if (!exclude.contains(p)) { result << p } }
    if (!result) {
        error "trigger_config.json: ${versionConfig.version} 'platforms' minus 'exclude_platforms' leaves no platforms to build"
    }
    return result.join(',')
}

/**
 * Parse a triggerParams value (from trigger level or version level) into a flat Map of key/value pairs.
 *
 * Supports:
 *   - List of { name: '...', value: '...' } or { key: '...', value: '...' } objects
 *   - List of single-key { FOO: 'bar' } maps
 *   - Map of { FOO: 'bar', BAZ: 'qux' }
 */
Map parseTriggerParams(Object raw) {
    if (raw == null) { return [:] }
    Map result = [:]
    if (raw instanceof Map) {
        (raw as Map).each { Object k, Object v ->
            if (k != null && v != null) {
                result[k.toString()] = v
            }
        }
    } else if (raw instanceof List) {
        for (Object item in (raw as List)) {
            if (item instanceof Map) {
                Map m = item as Map
                if (m.containsKey('name') && m.containsKey('value')) {
                    if (m.name != null && m.value != null) {
                        result[m.name.toString()] = m.value
                    }
                } else if (m.containsKey('key') && m.containsKey('value')) {
                    if (m.key != null && m.value != null) {
                        result[m.key.toString()] = m.value
                    }
                } else {
                    m.each { Object k, Object v ->
                        if (k != null && v != null) {
                            result[k.toString()] = v
                        }
                    }
                }
            }
        }
    }
    return result
}

/**
 * Trigger the launch job for the given version.
 *
 * Only per-run overrides are sent — the remaining parameters keep their
 * baked-in defaults (set by the seed job) so the "Build with parameters"
 * UI and the triggered-build sidebar both show the correct declared ordering
 * and group separators.  Forwarding all deploymentDefaults as individual
 * string/booleanParam values is intentionally avoided: it produces a flat,
 * ungrouped sidebar on the triggered build because Jenkins renders the
 * ParametersAction in the order params were passed, not the declared order.
 *
 * Per-run overrides sent:
 *   GROUP_UID              — deterministic trigger-sourced identifier (see buildTriggerGroupId)
 *   RELEASE_TYPE           — trigger-specific (WEEKLY / RELEASE)
 *   PLATFORMS              — versionConfig.platforms minus exclude_platforms (comma-joined),
 *                            otherwise "all"
 *   SCM_REF                — when provided by the trigger script
 *   OVERRIDE_PUBLISH_NAME  — when provided by the trigger script
 *   RUN_TESTS              — false when suppressTestingConditions resolves to "TESTS"
 *   ENABLE_TCK             — only sent (as false) when suppressTestingConditions
 *                            resolves to "TCK"; otherwise the default is kept
 *   triggerParams          — static parameters configured at trigger or version level
 *
 * @param launchJobBase      Jenkins path to the Build_openjdk_launchers folder
 * @param jdkVersion         Version string, e.g. "jdk21"
 * @param deploymentDefaults Merged default parameters for this deployment
 * @param versionConfig      Version entry from trigger_config.json (for suppressTestingConditions)
 * @param triggerResult      Parsed trigger-result.json Map from the trigger script
 * @param releaseType        RELEASE_TYPE value to forward, e.g. "WEEKLY" or "RELEASE"
 * @param triggerType        Trigger type stem, e.g. "detect-ga-tag"
 * @param triggerLevelParams Optional Map of parsed trigger-level triggerParams
 */
void triggerLaunchJob(String launchJobBase, String jdkVersion, Map deploymentDefaults,
                      Map versionConfig, Map triggerResult, String releaseType,
                      String triggerType, Map triggerLevelParams = [:]) {
    String vnum    = jdkVersion.replaceAll(/[^\d]/, '')
    String jobPath = "${launchJobBase}/Build_openjdk${vnum}_launch"

    // Evaluate suppressTestingConditions against the effective params for this run.
    Map effectiveParams = [:] + deploymentDefaults
    effectiveParams['RELEASE_TYPE'] = releaseType
    String suppression = evaluateSuppression(versionConfig, effectiveParams)
    boolean enableTesting = deploymentDefaults.getOrDefault('RUN_TESTS', true) as boolean
    if (suppression == 'TESTS') {
        enableTesting = false
    }
    boolean suppressTck = (suppression == 'TCK')
    String platforms = resolvePlatforms(versionConfig)

    // Build a deterministic, human-readable GROUP_UID that encodes the trigger
    // source so any downstream build job can be traced back to its origin.
    // See docs/TRIGGER_ARCHITECTURE.md §"GROUP_UID for trigger-launched builds".
    String groupId = buildTriggerGroupId(triggerType, jdkVersion, triggerResult.scmRef as String)

    // Send only the values that vary per trigger run.  All other parameters
    // retain their baked-in defaults, preserving declared order and grouping.
    List jobParams = [
        string(name: 'GROUP_UID',    value: groupId),
        string(name: 'RELEASE_TYPE', value: releaseType),
        string(name: 'PLATFORMS',    value: platforms),
        booleanParam(name: 'RUN_TESTS', value: enableTesting),
    ]
    if (suppressTck) {
        jobParams << booleanParam(name: 'ENABLE_TCK', value: false)
    }
    if (triggerResult.scmRef) {
        jobParams << string(name: 'SCM_REF', value: triggerResult.scmRef as String)
    }
    if (triggerResult.publishName) {
        jobParams << string(name: 'OVERRIDE_PUBLISH_NAME', value: triggerResult.publishName as String)
    }

    // Forward any static trigger parameters configured at the trigger or version level.
    Map versionLevelParams = parseTriggerParams(versionConfig.triggerParams)
    Map customParams = [:] + (triggerLevelParams ?: [:]) + versionLevelParams
    customParams.each { String name, Object val ->
        if (val instanceof Boolean) {
            jobParams << booleanParam(name: name, value: val as boolean)
        } else {
            jobParams << string(name: name, value: val?.toString() ?: '')
        }
    }

    String extraLog = customParams ? " | TRIGGER_PARAMS=${customParams}" : ''
    echo "Triggering ${jobPath} | GROUP_UID=${groupId} | SCM_REF=${triggerResult.scmRef ?: '(HEAD)'} | RELEASE_TYPE=${releaseType} | PLATFORMS=${platforms} | RUN_TESTS=${enableTesting} | TCK_SUPPRESSED=${suppressTck}${extraLog}"
    build(job: jobPath, parameters: jobParams, wait: false, propagate: false)
    echo "✓ Triggered ${jobPath}"
}

/**
 * Build a deterministic, human-readable GROUP_UID for a trigger-launched build.
 *
 * Format: trigger-<type-slug>-<version>-<scmRef-or-date>
 *
 *   type-slug    — triggerType with the leading "detect-" stripped and any
 *                  non-alphanumeric/dot/plus/hyphen characters replaced by "-"
 *   version      — JDK version string, e.g. "jdk21"
 *   scmRef       — the scmRef from trigger-result.json when non-empty (e.g.
 *                  "jdk-21.0.13+7_adopt"), otherwise the UTC date "yyyyMMdd"
 *
 * Examples:
 *   detect-ga-tag + jdk21 + jdk-21.0.13+7_adopt  → trigger-ga-tag-jdk21-jdk-21.0.13+7_adopt
 *   detect-build-tag-for-github-release + jdk28   → trigger-build-tag-jdk28-jdk-28+5_adopt
 *   weekly-head + jdk27 + (no scmRef)             → trigger-weekly-head-jdk27-20250601
 *
 * Using a deterministic ID (rather than a random UUID) means that if the same
 * tag is re-detected, the same GROUP_UID is produced — making it trivially
 * de-duplicatable at the group level without any extra state.
 *
 * @param triggerType  Trigger type stem, e.g. "detect-ga-tag"
 * @param jdkVersion   Version string, e.g. "jdk21"
 * @param scmRef       SCM reference from trigger-result.json (may be null/empty)
 * @return             Deterministic GROUP_UID string
 */
@NonCPS
String buildTriggerGroupId(String triggerType, String jdkVersion, String scmRef) {
    // Strip the redundant "detect-" prefix; sanitise remaining chars.
    String typeSlug = triggerType
        .replaceFirst(/^detect-/, '')
        .replaceAll(/[^a-zA-Z0-9._+\-]/, '-')

    // Use scmRef when available; fall back to today's UTC date for HEAD builds.
    String refSlug = scmRef?.trim()
        ? scmRef.trim().replaceAll(/[^a-zA-Z0-9._+\-]/, '-')
        : new Date().format('yyyyMMdd', TimeZone.getTimeZone('UTC'))

    return "trigger-${typeSlug}-${jdkVersion}-${refSlug}"
}

// ---------------------------------------------------------------------------
// Pipeline
// ---------------------------------------------------------------------------

pipeline {
    agent none

    // NOTE: The cron trigger schedule is baked in by the seed job for each
    // trigger type — not defined here so it does not reset on every SCM checkout.

    options {
        timestamps()
        disableConcurrentBuilds()
    }

    stages {

        stage('Detect & Trigger') {
            agent { label 'ci.role.worker' }
            steps {
                // Clean any leftovers from a previous aborted or failed run before
                // the checkouts and trigger scripts write their output files.
                // cleanWs() in post{always} handles the normal case; this guards
                // the abnormal case (agent lost, build aborted mid-run) where the
                // post block never ran and stale trigger-result.json files remain.
                cleanWs()
                script {
                    checkout scm   // ci-adoptium-pipelines — for scripts/triggers/, scripts/lib/, job-dsl/

                    dir('config-repo') {
                        checkout([
                            $class: 'GitSCM',
                            branches: [[name: "*/${params.CONFIG_REPO_BRANCH}"]],
                            userRemoteConfigs: [[
                                url: params.CONFIG_REPO_URL,
                                credentialsId: params.CONFIG_REPO_CREDENTIALS_ID ?: ''
                            ]]
                        ])
                    }

                    // ── Reseed launch jobs ────────────────────────────────────────────
                    // Re-run the seed DSL before firing any launch job to ensure every
                    // launch job's parameter definitions match the config repo exactly.
                    // This corrects any admin drift (e.g. a default value manually
                    // changed in the Jenkins UI) before the trigger build is scheduled.
                    // The config repo is always the source of truth — if a version has
                    // been removed from activeJdkVersions its job is deleted here, just
                    // as a scheduled seed run would do.
                    echo "=== Reseeding launch jobs before trigger ==="
                    def seedHelper = load('ci/jenkins/lib/SeedHelper.groovy')
                    seedHelper.reseedForTrigger(
                        params.CONFIG_REPO_URL,
                        params.CONFIG_REPO_BRANCH,
                        env.GIT_COMMIT,          // SHA of the pipeline repo checked out above
                        params.PIPELINE_BASE_FOLDER ?: '',  // root folder — may be empty for Jenkins root
                        params.DEPLOYMENT_NAME,  // restrict reseed to this deployment only
                        params.PIPELINES_REPO_URL    ?: '',  // keep launch jobs on the same pipelines repo/branch
                        params.PIPELINES_REPO_BRANCH ?: ''
                    )
                    echo "✓ Launch jobs reseeded"

                    def credentialHelper = load('ci/jenkins/lib/CredentialHelper.groovy')
                    def triggerRunner    = load('ci/jenkins/lib/TriggerScriptRunner.groovy')

                    // Load vendor credential config and pass it to TriggerScriptRunner so
                    // it can inject GITHUB_TOKEN (and any future env-var credential) using
                    // the same CredentialHelper.withEnvVarCredential() logic as StageScriptRunner.
                    if (fileExists('config-repo/jenkins_credential_config.json')) {
                        Map credCfg = readJSON(file: 'config-repo/jenkins_credential_config.json')
                        env.JENKINS_API_CREDENTIALS_ID = credCfg?.jenkinsApiCredentialsId ?: ''
                        // Serialise the 'credentials' sub-map to a JSON string.
                        // writeJSON (Pipeline Utility Steps) is sandbox-safe; JsonOutput is not.
                        writeJSON file: 'trigger-cred-defs.tmp.json', json: (credCfg?.credentials ?: [:])
                        String credDefsJson = readFile('trigger-cred-defs.tmp.json').trim()
                        sh 'rm -f trigger-cred-defs.tmp.json'
                        triggerRunner.setCredentialHelper(credentialHelper, credDefsJson)
                    } else {
                        triggerRunner.setCredentialHelper(credentialHelper)
                    }

                    List versions           = new JsonSlurper().parseText(params.TRIGGER_VERSIONS_JSON) as List
                    Map  deploymentDefaults = new JsonSlurper().parseText(params.DEFAULT_PARAMETERS_JSON) as Map
                    Object rawTriggerParams = params.TRIGGER_PARAMS_JSON ? new JsonSlurper().parseText(params.TRIGGER_PARAMS_JSON) : []
                    Map  triggerLevelParams = parseTriggerParams(rawTriggerParams)
                    String triggerType      = params.TRIGGER_TYPE
                    String deploymentBase   = params.PIPELINE_BASE_FOLDER?.trim()
                        ? "${params.PIPELINE_BASE_FOLDER}/${params.DEPLOYMENT_NAME}"
                        : params.DEPLOYMENT_NAME
                    String launchJobBase    = "${deploymentBase}/Build_openjdk_launchers"

                    echo "=== Trigger: ${triggerType} | Deployment: ${params.DEPLOYMENT_NAME} ==="
                    echo "    Launch job base : ${launchJobBase}"
                    echo "    Versions        : ${versions.findAll { it.enabled }.collect { it.version }.join(', ')}"

                    Map triggerJobs = [:]
                    versions.findAll { Map v -> v.enabled == true }.each { Map versionConfig ->
                        String version = versionConfig.version
                        triggerJobs[version] = {
                            stage("${triggerType} — ${version}") {
                                echo "Processing ${triggerType} for ${version}"

                                Map result = triggerRunner.run(triggerType, versionConfig)

                                boolean shouldTrigger = (result.shouldTrigger == true || result.detected == true)

                                if (!shouldTrigger) {
                                    echo "↷ ${version}: already published or no new tag detected — skipping"
                                    return
                                }

                                String dedupBuildType = result.dedupBuildType as String
                                if (!dedupBuildType) {
                                    error "Trigger script result for '${triggerType}' did not return the required 'dedupBuildType' field. " +
                                          "Please update the trigger script to return 'dedupBuildType' ('NONE' or 'NOT_ALREADY_BUILT') in trigger-result.json."
                                }

                                String releaseType = (result.releaseType as String ?: 'NIGHTLY').toUpperCase()

                                if (dedupBuildType == 'NONE') {
                                    triggerLaunchJob(launchJobBase, version, deploymentDefaults,
                                        versionConfig, result, releaseType, triggerType, triggerLevelParams)

                                } else if (dedupBuildType == 'NOT_ALREADY_BUILT') {
                                    String scmRef = result.scmRef as String
                                    if (!scmRef) {
                                        error "Trigger script for '${triggerType}' returned 'dedupBuildType' of 'NOT_ALREADY_BUILT' but 'scmRef' is empty or missing. " +
                                              "An SCM reference is strictly required to perform deduplication checks."
                                    }

                                    String vnum      = version.replaceAll(/[^\d]/, '')
                                    String launchJob = "${launchJobBase}/Build_openjdk${vnum}_launch"
                                    String buildStatus = 'NOT_FOUND'

                                    if (env.JENKINS_API_CREDENTIALS_ID?.trim()) {
                                        withCredentials([
                                            usernamePassword(
                                                credentialsId: env.JENKINS_API_CREDENTIALS_ID,
                                                usernameVariable: 'JENKINS_API_USER',
                                                passwordVariable: 'JENKINS_API_TOKEN'
                                            )
                                        ]) {
                                            buildStatus = checkExistingBuildForScmRef(launchJob, scmRef)
                                        }
                                    } else {
                                        error "jenkinsApiCredentialsId is not configured in jenkins_credential_config.json — " +
                                            "cannot perform dedup check for ${triggerType}. " +
                                            "Set jenkinsApiCredentialsId to a Jenkins API token credential and re-run."
                                    }

                                    if (buildStatus == 'IN_PROGRESS') {
                                        echo "↷ ${version}: build already in progress for ${scmRef} — skipping"
                                    } else if (buildStatus == 'ALREADY_BUILT') {
                                        echo "↷ ${version}: already built for ${scmRef} — skipping"
                                    } else {
                                        // NOT_FOUND — trigger
                                        triggerLaunchJob(launchJobBase, version, deploymentDefaults,
                                            versionConfig, result, releaseType, triggerType, triggerLevelParams)
                                    }
                                } else {
                                    error "Unknown dedupBuildType '${dedupBuildType}' returned in trigger-result.json"
                                }
                            }
                        }
                    }

                    parallel triggerJobs
                }
            }
            post { always { cleanWs() } }
        }
    }

    post {
        success  { echo '✓ Trigger pipeline completed' }
        failure  { echo '✗ Trigger pipeline failed' }
        unstable { echo '⚠ Trigger pipeline unstable' }
    }
}

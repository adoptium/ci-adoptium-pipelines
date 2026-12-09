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
 * StageScriptRunner — vendor-overridable stage script resolution and execution.
 *
 * Loaded with:
 *   def stageRunner = load('ci/jenkins/lib/StageScriptRunner.groovy')
 *
 * This file is a CpsScript. All pipeline steps (echo, sh, env, load, fileExists,
 * etc.) are called directly — no 'steps.' prefix, no init(this) delegation.
 *
 * Resolution order for run(stem):
 *   1. config-repo/vendor-scripts/<stem>.groovy ← vendor override (Groovy)
 *   2. config-repo/vendor-scripts/<stem>.sh     ← vendor override (shell)
 *   3. config-repo/vendor-scripts/<stem>.py     ← vendor override (Python)
 *   4. scripts/stages/<stem>.groovy             ← default (Groovy)
 *   5. scripts/stages/<stem>.sh                 ← default (shell)
 *   6. scripts/stages/<stem>.py                 ← default (Python)
 *   7. no-op → returns 0
 *
 * .groovy scripts receive the config Map as their call() argument.
 * .sh and .py scripts receive config via environment variables set by initializeStage().
 *
 * Container dispatch:
 *   When BUILD_CONTAINER_ID is set (by NodeAgentHelper.withBuildAgent), .sh
 *   and .py scripts are dispatched into the running container via
 *   `docker exec` or `podman exec` with -w set to BUILD_CONTAINER_WORKSPACE.
 *   .groovy scripts always run on the host JVM and cannot be dispatched
 *   automatically — a warning is logged.
 *
 * Public API:
 *   run(scriptStem, config=null) → int exit code (0 = success)
 */

/**
 * Build the -e flag arguments for `docker/podman exec` containing all
 * pipeline environment variables the stage scripts depend on.
 *
 * Why we enumerate explicitly (not printenv or env.getEnvironment()):
 *   - env.getEnvironment() is blocked by the Jenkins script security sandbox.
 *   - printenv dumps the host shell environment, which does NOT include vars
 *     set via Groovy env.X = ... or withEnv() — those live in the CPS engine,
 *     not in the shell process.
 *   - Explicit enumeration avoids accidentally forwarding Jenkins credential
 *     secrets (e.g. SSH keys, API tokens) into the container.
 *
 * Why we set HOME, PATH, GIT_ASKPASS etc. explicitly:
 *   `docker/podman exec` starts with a minimal environment — not a login shell.
 *   No profile scripts are sourced, so the image's PATH additions and HOME
 *   setting are lost.  Specifically:
 *     - HOME is unset or '/': git uses HOME for temp files; writing to '/' as
 *       the container user fails and git reports "Out of memory".
 *     - /usr/local/libexec/git-core is not on PATH: git cannot find its own
 *       git-remote-https transport helper and fails with "Out of memory".
 *     - GIT_ASKPASS / SSH_ASKPASS point to Jenkins agent binaries that don't
 *       exist inside the container; git tries to exec them and fails.
 */
String containerEnvFlags() {
    // Derived/resolved CONFIG_* vars set by ConfigHelper.generatePipelineConfig().
    // Raw stage param values (SIGN_ARTIFACTS, RUN_TESTS, etc.) are NOT listed here —
    // they arrive automatically via the STAGE_PARAM_NAMES dynamic block below.
    List vars = [
        'WORKSPACE',
        'PIPELINE_ROOT',
        'CONFIG_REPO_ROOT',
        'CONFIG_FILE',
        'TARGET_DIR',
        'INPUT_ARTIFACTS_DIR',
        'BUILD_OUTPUT_DIR',
        'BUILD_NUMBER',
        'BUILD_UID',
        'GROUP_UID',
        'JOB_NAME',
        'BUILD_URL',
        // Fixed job-level params — not in collated stage params so not in STAGE_PARAM_NAMES
        'RELEASE_TYPE',
        'CLEAN_WORKSPACE_AFTER_STAGE',
        // Derived platform identity — from pipeline-config.json buildConfig
        'CONFIG_VARIANT',
        'CONFIG_TARGET_OS',
        'CONFIG_ARCHITECTURE',
        'CONFIG_JAVA_TO_BUILD',
        'CONFIG_NODE_LABEL',
        // Config-file baseline args — merged with EXTRA_BUILD_ARGS/EXTRA_CONFIGURE_ARGS by stage scripts
        'CONFIG_BUILD_ARGS',
        'CONFIG_CONFIGURE_ARGS',
        // Resolved refs — may differ from raw stage params when config repo defaults are used
        'CONFIG_BUILD_REF',
        'CONFIG_BUILD_REPO_URL',
        'CONFIG_AQA_REF',
        // Docker/Podman — from platform config, no stage param equivalent
        'CONFIG_DOCKER_IMAGE',
        'CONFIG_DOCKER_REGISTRY',
        'CONFIG_DOCKER_CREDENTIAL',
        'CONFIG_DOCKER_ARGS',
        'CONFIG_PODMAN_ARGS',
    ]

    // Also forward all collated stage params (names baked into STAGE_PARAM_NAMES
    // at job-generation time by the Job DSL). This ensures any vendor-specific
    // parameter (e.g. OPENJ9_REPO) is automatically available inside the container
    // without needing manual additions to the list above.
    List stageParamNames = (env.getProperty('STAGE_PARAM_NAMES') ?: '')
        .split(',')
        .collect { String name -> name.trim() }
        .findAll { String name -> name }
    vars = vars + stageParamNames

    // Forward node-level boot JDK locations (set in the Jenkins node config, e.g.
    // JDK10_BOOT_DIR=/usr/lib/jvm/jdk-10) so the build finds them instead of
    // downloading a boot JDK.  CONFIG_JAVA_TO_BUILD is the openjdk repo name
    // (jdk11u, jdk8u, jdk), not a version, so extract the digits.  For jdk<N>[u]
    // the build may need JDK<N-1>_BOOT_DIR and JDK<N>_BOOT_DIR.  For the "jdk"
    // head repo the version is unknown, so the versioned vars are skipped.
    // Vars that are unset are filtered out below.
    String javaVersionDigits = (env.getProperty('CONFIG_JAVA_TO_BUILD') ?: '').replaceAll(/[^0-9]/, '')
    if (javaVersionDigits.isInteger()) {
        int javaVersion = javaVersionDigits.toInteger()
        vars = vars + ["JDK${javaVersion - 1}_BOOT_DIR".toString(), "JDK${javaVersion}_BOOT_DIR".toString()]
    }
    vars = vars + ['JDK_BOOT_DIR', 'JAVA_HOME']

    // Forward credential env vars injected by CredentialHelper.withStageCredentials()
    // via withCredentials().  STAGE_CREDENTIAL_ENV_VARS is set to the injected var
    // *names* before withCredentials() is entered, and cleared in finally afterward,
    // so it is always in sync with the active bindings.
    // containerEnvFlags() is called from within _dispatch(), which runs inside the
    // withCredentials() scope, so env.getProperty() resolves the live injected values.
    // Jenkins masks those values in logs wherever they appear.
    List credEnvVarNames = (env.getProperty('STAGE_CREDENTIAL_ENV_VARS') ?: '')
        .split(',')
        .collect { String name -> name.trim() }
        .findAll { String name -> name }
    vars = vars + credEnvVarNames

    // Use shell variable expansion (${VAR}) rather than Groovy GString interpolation
    // so that secret values are never baked into the Groovy string passed to sh().
    // Jenkins only masks secrets that remain as environment variable references up
    // until the shell receives them; once a secret is embedded in a Groovy string
    // it is already "in the clear" in the CPS engine and the warning is raised.
    List flags = vars
        .unique()
        .findAll { String v -> env.getProperty(v) != null && env.getProperty(v) != '' }
        .collect { String v -> "-e \"${v}=\${${v}}\"" }

    // GitHub token authentication — forward git-askpass.sh path if set by _withGitAuth().
    // GITHUB_TOKEN itself is already forwarded above via the STAGE_CREDENTIAL_ENV_VARS block
    // (withCredentials injects it into env and Jenkins masks it wherever it appears in logs).
    // GIT_ASKPASS must be forwarded explicitly because it is set via withEnv() rather than
    // withCredentials(), so it is not tracked in STAGE_CREDENTIAL_ENV_VARS.
    String gitAskPass = env.getProperty('GIT_ASKPASS')
    if (gitAskPass) {
        // Override any host-side askpass entry already in the flags list.
        flags.removeAll { String f -> f.startsWith('-e "GIT_ASKPASS=') }
        // groovylint-disable-next-line GStringExpressionWithinString
        flags << "-e 'GIT_ASKPASS=\${GIT_ASKPASS}'"
    } else {
        // No GitHub auth — clear any Jenkins agent-side askpass binary that does not
        // exist inside the container.
        flags << "-e 'GIT_ASKPASS='"
    }
    flags << "-e 'SSH_ASKPASS='"
    flags << "-e 'GIT_TERMINAL_PROMPT=0'"

    // Ensure the image's tools directory is on PATH.  The build image installs
    // git and its helpers under /usr/local; git-remote-https lives in
    // /usr/local/libexec/git-core which is not on the default exec PATH.
    flags << "-e 'PATH=/usr/local/libexec/git-core:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'"

    // Set HOME to the Jenkins agent's home directory.  The host home is
    // bind-mounted into the container at the same path (by NodeAgentHelper),
    // so it is writable.  Without a valid HOME, git's temp-file allocation fails.
    // groovylint-disable-next-line GStringExpressionWithinString
    flags << "-e 'HOME=\${HOME}'"

    return flags.join(' ')
}

/**
 * Parse a properties file content string and return a Map<String,String>.
 *
 * Skips blank lines and lines whose first non-whitespace character is '#'.
 * Lines must have the form KEY=VALUE; lines without '=' are skipped.
 */
@NonCPS
private Map<String, String> _parsePropertiesContent(String content) {
    Map<String, String> result = [:]
    content.split('\n').each { String line ->
        String trimmed = line.trim()
        if (!trimmed || trimmed.startsWith('#')) { return }
        int eq = trimmed.indexOf('=')
        if (eq < 1) { return }
        String key   = trimmed.substring(0, eq).trim()
        String value = trimmed.substring(eq + 1).trim()
        if (key) { result[key] = value }
    }
    return result
}

/**
 * Read a .properties file and return a Map<String,String> of its entries.
 *
 * Returns an empty map if the file does not exist.
 */
private Map<String, String> _parseProperties(String path) {
    if (!fileExists(path)) {
        return [:]
    }
    return _parsePropertiesContent(readFile(path))
}

/**
 * Replace {os} and {arch} placeholders in constant values with the pipeline's
 * CONFIG_TARGET_OS / CONFIG_ARCHITECTURE.  A placeholder is left untouched when
 * the corresponding env var is not set.
 */
@NonCPS
private Map<String, String> _resolvePlatformPlaceholders(Map<String, String> constants, String targetOs, String architecture) {
    Map<String, String> result = [:]
    constants.each { String k, String v ->
        String resolved = v
        if (targetOs)     { resolved = resolved.replace('{os}', targetOs) }
        if (architecture) { resolved = resolved.replace('{arch}', architecture) }
        result[k] = resolved
    }
    return result
}

/**
 * Load merged stage constants from core + optional vendor properties files.
 *
 * Reads scripts/stages/stage-constants.properties (core defaults) and, when
 * config-repo/vendor-scripts/vendor-constants.properties exists, overlays
 * vendor values on top.  Returns a Map<String,String> of all constants.
 *
 * Values may contain {os} and {arch} placeholders (e.g.
 * BUILD_OUTPUT_DIR=build_output/{os}/{arch}/temurin) which are resolved from
 * env.CONFIG_TARGET_OS and env.CONFIG_ARCHITECTURE.
 */
Map<String, String> loadStageConstants() {
    Map<String, String> constants = _parseProperties('scripts/stages/stage-constants.properties')
    Map<String, String> vendor    = _parseProperties('config-repo/vendor-scripts/vendor-constants.properties')
    constants.putAll(vendor)
    return _resolvePlatformPlaceholders(constants, env.CONFIG_TARGET_OS, env.CONFIG_ARCHITECTURE)
}

/**
 * Resolve the TARGET_DIR for a given stage stem.
 *
 * Always derived from the current WORKSPACE so it is valid on whichever agent
 * the stage runs on — never a path from a prior stage on a different agent.
 * The Jenkinsfile can call this to obtain the value for post-run archive blocks
 * without duplicating the derivation logic.
 *
 * @param scriptStem  Stage stem e.g. '020-build'
 * @return Absolute path: <WORKSPACE>/<scriptStem>-output
 */
String resolveTargetDir(String scriptStem) {
    return "${env.WORKSPACE}/${scriptStem}-output"
}

/**
 * Resolve and execute a stage script, returning an exit code.
 *
 * @param scriptStem  Script stem e.g. '130-smoke-tests'
 * @param config      Pipeline config map — forwarded to .groovy scripts as the call() argument.
 *                    .sh and .py scripts receive config via environment variables.
 * @return int exit code — 0 = success, non-zero = failure.
 */
// CredentialHelper instance — injected by Jenkinsfile.declarative after load().
// Null when running without credential support (e.g. Restart from Stage where
// Initialize was skipped); _withStageCredentials() falls back to body() directly.
// credentialHelper is intentionally untyped (CPS script binding field).
credentialHelper = null

void setCredentialHelper(helper) {
    credentialHelper = helper
}

/**
 * Resolve and execute a stage script, returning an exit code.
 *
 * Wraps the dispatch in a credential scope via CredentialHelper.withStageCredentials()
 * so vendor stage overrides receive any credentials declared in
 * jenkins_credential_config.json without any change to call sites in
 * Jenkinsfile.declarative.
 *
 * @param scriptStem  Script stem e.g. '130-smoke-tests'
 * @param config      Pipeline config map — forwarded to .groovy scripts as the call() argument.
 *                    .sh and .py scripts receive config via environment variables.
 * @return int exit code — 0 = success, non-zero = failure.
 */
int run(String scriptStem, Map config = null) {
    final int EXIT_SUCCESS = 0
    List candidates = [
        [path: "config-repo/vendor-scripts/${scriptStem}.groovy", type: 'groovy'],
        [path: "config-repo/vendor-scripts/${scriptStem}.sh",     type: 'sh'],
        [path: "config-repo/vendor-scripts/${scriptStem}.py",     type: 'py'],
        [path: "scripts/stages/${scriptStem}.groovy",             type: 'groovy'],
        [path: "scripts/stages/${scriptStem}.sh",                 type: 'sh'],
        [path: "scripts/stages/${scriptStem}.py",                 type: 'py'],
    ]

    Map found = candidates.find { Map c -> fileExists(c.path) }

    if (!found) {
        echo "ℹ️  No script found for '${scriptStem}' — stage is a no-op"
        return EXIT_SUCCESS
    }

    echo "▶ Running ${found.type.toUpperCase()} stage script: ${found.path}"

    // Scope the stage input contract variables to this run() call via withEnv()
    // so they are derived fresh from the current WORKSPACE on every invocation
    // and never leak a stale value from a prior stage into the global env.
    //
    // TARGET_DIR           — stage output directory, always under the current WORKSPACE.
    // CONFIG_FILE          — pipeline config written by initializeStage() to WORKSPACE root.
    // INPUT_ARTIFACTS_DIR  — artifacts copied into WORKSPACE root by initializeStage().
    //
    // Stage constants (BUILD_OUTPUT_DIR etc.) are loaded from the .properties files
    // and injected here so every script type (.sh, .py, .groovy) can read them
    // without any per-script sourcing step.
    //
    // withEnv() is a scoped override: the values are visible to everything called
    // within the closure (including _dispatch → sh → the stage script) but revert
    // to their previous values when the closure returns.
    String targetDir = resolveTargetDir(scriptStem)
    String workspace = env.WORKSPACE

    Map<String, String> stageConstants = loadStageConstants()
    List<String> constantEnvEntries = stageConstants.collect { String k, String v -> "${k}=${v}" }

    withEnv([
        "TARGET_DIR=${targetDir}",
        "CONFIG_FILE=${workspace}/pipeline-config.json",
        "INPUT_ARTIFACTS_DIR=${workspace}",
    ] + constantEnvEntries) {
        int exitCode = EXIT_SUCCESS
        _withStageCredentials(scriptStem) {
            exitCode = _dispatch(found, config)
        }

        // Archive stage outputs from TARGET_DIR into the Jenkins artifact store.
        if (fileExists(targetDir)) {
            _archiveStageOutputs(scriptStem, targetDir)
        }

        return exitCode
    }
}

/**
 * Archive output artifacts from TARGET_DIR.
 *
 * stageOutputArtifacts patterns from <stem>.params.json are relative to
 * TARGET_DIR — no subfolder indirection is applied.
 */
private void _archiveStageOutputs(String scriptStem, String targetDir) {
    List outputPatterns = _resolveOutputArtifacts(scriptStem)
    // null  → key absent → default ['**/*'] was applied inside _resolveOutputArtifacts().
    // []    → stageOutputArtifacts explicitly empty → "archive nothing".
    if (outputPatterns?.isEmpty()) {
        return
    }

    dir(targetDir) {
        outputPatterns.each { String pattern ->
            archiveArtifacts artifacts: pattern,
                             fingerprint: true,
                             allowEmptyArchive: true
        }
    }
}

/**
 * Resolve stageOutputArtifacts for a stage from collated-stage-params.json.
 */
@NonCPS
private List _resolveOutputArtifacts(String scriptStem) {
    if (env.COLLATED_STAGE_OUTPUT_ARTIFACTS) {
        try {
            Map outputMap = new groovy.json.JsonSlurper().parseText(env.COLLATED_STAGE_OUTPUT_ARTIFACTS)
            if (outputMap.containsKey(scriptStem)) {
                List rawList = (List) outputMap[scriptStem]
                // Preserve an explicitly-empty list — it means "archive nothing".
                return rawList.collect { String pat -> _substituteEnvVars(pat) }
            }
        } catch (Exception ignored) {
        }
    }
    // Key absent (or JSON unparseable): fall back to wildcard default.
    return ['**/*']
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
 * Delegate to CredentialHelper.withStageCredentials() if available, otherwise
 * call body() directly.  Provides graceful degradation when credentialHelper
 * has not been injected (e.g. Restart from Stage skipping Initialize).
 */
private void _withStageCredentials(String stageId, Closure body) {
    if (credentialHelper) {
        credentialHelper.withStageCredentials(stageId, body)
    } else {
        body()
    }
}

/**
 * Write git-askpass.sh to the workspace and wrap body() in a withEnv() scope
 * that sets GIT_ASKPASS to its path, when GITHUB_TOKEN is available.
 *
 * Why GIT_ASKPASS instead of embedding the token in a git config value:
 *   GIT_ASKPASS is a *path* to a script — the token value never appears in any
 *   withEnv() argument string.  The token stays in the GITHUB_TOKEN env var,
 *   which withCredentials() already masks in Jenkins logs.  Embedding the token
 *   in a GIT_CONFIG_VALUE_* or url.insteadOf string would place it in a variable
 *   that Jenkins does not mask.
 *
 * git-askpass.sh content:  #!/bin/sh\necho "${GITHUB_TOKEN}"\n
 * No secret literal — git calls it at auth time and it reads GITHUB_TOKEN from
 * its inherited environment at that moment.
 *
 * git-askpass.sh is written to WORKSPACE and wiped by cleanWs() after every stage.
 *
 * Applies to all script types:
 *   .sh/.py  — shell spawned by sh() inherits GIT_ASKPASS from withEnv scope.
 *   .groovy  — every sh("git ...") call inside the loaded Groovy script also
 *              inherits GIT_ASKPASS from this surrounding withEnv scope.
 *
 * If GITHUB_TOKEN is absent (vendor has not configured a GitHub PAT credential)
 * body() is called directly with zero overhead.
 */
private void _withGitAuth(Closure body) {
    String token = env.getProperty('GITHUB_TOKEN')
    if (!token) {
        body()
        return
    }

    String askPassPath = "${env.WORKSPACE}/git-askpass.sh"
    // groovylint-disable-next-line GStringExpressionWithinString
    writeFile file: 'git-askpass.sh', text: '#!/bin/sh\necho "${GITHUB_TOKEN}"\n'
    sh "chmod +x '${askPassPath}'"
    echo '🔑 GitHub token present — git HTTPS operations will be authenticated via GIT_ASKPASS'

    withEnv(["GIT_ASKPASS=${askPassPath}"]) {
        body()
    }
}

/**
 * Dispatch a resolved stage script and return its exit code.
 *
 * Called from within the credential scope established by _withStageCredentials()
 * so that containerEnvFlags() — invoked for container dispatch — sees the live
 * withCredentials()-injected values via env.getProperty().
 *
 * Wrapped by _withGitAuth() so GIT_ASKPASS is active for all three script types:
 *   .sh/.py  — shell inherits GIT_ASKPASS from the withEnv scope.
 *   .groovy  — every sh("git ...") inside the loaded script inherits GIT_ASKPASS
 *              from the enclosing withEnv scope transparently.
 */
private int _dispatch(Map found, Map config) {
    final int EXIT_SUCCESS = 0
    String containerId = env.BUILD_CONTAINER_ID?.trim()
    String containerWs = env.BUILD_CONTAINER_WORKSPACE?.trim()
    String runtime     = env.BUILD_CONTAINER_RUNTIME?.trim() ?: 'docker'

    // Ensure workspace and TARGET_DIR exist on the host.  initializeStage()
    // calls cleanWs() which wipes and recreates the workspace after the
    // container starts; these mkdir calls run as the host Jenkins agent user
    // so the container (which owns those paths via the bind-mount) can enter them.
    //
    // cleanWs() uses deferred wipeout: it moves the old workspace to a temp
    // location and creates a fresh empty directory.  Jenkins workspace-cleanup
    // may create that directory with mode 700 (no group/other execute bit).
    // The container's bind-mount sees the same directory, so the container
    // process cannot traverse into it even though it runs as the same uid.
    // chmod u+rX ensures the owner can always read and search the workspace.
    if (containerId) {
        sh "mkdir -p '${containerWs}' && chmod -R u+rX '${containerWs}'"
        // Verify what the container actually sees after chmod
        sh "${runtime} exec -w '${containerWs}' '${containerId}' ls -la"
        sh "${runtime} exec -w '${containerWs}' '${containerId}' ls -la scripts/stages/"
    }
    if (env.TARGET_DIR) {
        sh "mkdir -p '${env.TARGET_DIR}'"
    }

    int exitCode = EXIT_SUCCESS
    _withGitAuth {
        switch (found.type) {
            case 'sh':
                if (containerId) {
                    String eFlags = containerEnvFlags()
                    exitCode = sh(script: "${runtime} exec ${eFlags} -w '${containerWs}' '${containerId}' bash '${found.path}'", returnStatus: true)
                } else {
                    exitCode = sh(script: "bash ${found.path}", returnStatus: true)
                }
                break

            case 'groovy':
                // Groovy scripts run on the host JVM (Jenkins CPS engine) and cannot
                // be dispatched into the container automatically.  Any sh() calls
                // inside such a script will run on the host, not in the container.
                if (containerId) {
                    echo "⚠️  WARNING: Groovy stage script '${found.path}' is running on the host JVM " +
                         "while the build agent is a container (BUILD_CONTAINER_ID=${containerId}). " +
                         'Options: ' +
                         '(1) Convert to a .sh or .py script — these are dispatched into the container automatically. ' +
                         "(2) Issue '${runtime} exec' calls directly using BUILD_CONTAINER_ID and BUILD_CONTAINER_WORKSPACE."
                }
                def script = load(found.path)
                exitCode = script(config) ?: EXIT_SUCCESS
                break

            case 'py':
                // python-runner.sh resolves python3/python and execs the script.
                if (containerId) {
                    String eFlags = containerEnvFlags()
                    exitCode = sh(script: "${runtime} exec ${eFlags} -w '${containerWs}' '${containerId}' scripts/lib/python-runner.sh '${found.path}'", returnStatus: true)
                } else {
                    exitCode = sh(script: "scripts/lib/python-runner.sh '${found.path}'", returnStatus: true)
                }
                break
        }
    }
    return exitCode
}

return this

// Made with Bob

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
 * NodeAgentHelper — container agent lifecycle for build stages.
 *
 * Loaded with:
 *   def nodeAgentHelper = load('ci/jenkins/lib/NodeAgentHelper.groovy')
 *
 * This file is a CpsScript. All pipeline steps (echo, sh, node, etc.)
 * are called directly — no 'steps.' prefix.
 *
 * =========================================================================
 * WHY WE USE A SCRIPTED CONTAINER APPROACH (not docker.image().inside())
 * =========================================================================
 *
 * The standard Jenkins Docker plugin (docker.image().inside()) has hard-coded
 * behaviours that break builds across various node environments:
 *
 *   1. It always injects -t (allocate pseudo-TTY).  On rootless Podman
 *      there is no daemon — the runtime tries to open a TTY directly on
 *      the calling process and hangs indefinitely when the Jenkins agent
 *      has no controlling terminal.  This flag cannot be suppressed via
 *      dockerArgs because Jenkins appends its own flags after ours.
 *
 *   2. It offers no control over runtime-specific flags like Podman's
 *      --userns keep-id mapping.
 *
 * Our solution: call the container runtime directly via sh() so we have
 * full control of every flag:
 *
 *   - Docker: runs with -u <hostUid>:<hostGid> so container processes execute
 *     as the unprivileged host Jenkins user, ensuring files created in the
 *     workspace are owned by the host agent user and workspace cleanup
 *     (cleanWs) succeeds without permission errors.
 *     Only the workspace and @tmp paths are bind-mounted (no home dir mount).
 *
 *   - Podman: runs with --userns keep-id:uid=<hostUid>,gid=<hostGid> and
 *     -u <hostUid>:<hostGid> so the host user is mapped 1:1 into the container's
 *     user namespace and processes execute as that non-root user.
 *     Only the workspace and @tmp paths are bind-mounted (with :rw,z for SELinux).
 *     The parent home directory is intentionally NOT mounted: mounting both the
 *     home dir and a workspace subdirectory causes the workspace-specific mount to
 *     be shadowed/inaccessible on rootless Podman with keep-id on RHEL 8.
 *     The :z SELinux relabel is required because without it, SELinux denies
 *     container access to files even when uid/gid match the host user.
 *
 * =========================================================================
 *
 * Public API:
 *   withBuildAgent(body)
 *     → Allocates a node by CONFIG_NODE_LABEL and, when CONFIG_DOCKER_IMAGE
 *       is set, runs the body inside that container using the scripted
 *       approach described above.  Falls back to a plain node when no
 *       image is configured.
 *
 *   isPodmanNode()
 *     → Returns true when the container runtime on the current node is
 *       Podman (detected via 'docker --version').  Must be called inside
 *       a node() block.
 *
 * Config env vars (set by ConfigHelper.generatePipelineConfig):
 *   CONFIG_DOCKER_IMAGE      — image to run (e.g. ghcr.io/adoptium/adoptium_build_image:centos7_linux-amd64)
 *                              Images beginning with "localhost/" are assumed to already exist in the
 *                              node's local docker/podman image store and are never pulled.
 *   CONFIG_DOCKER_REGISTRY   — registry URL for login (optional)
 *   CONFIG_DOCKER_CREDENTIAL — Jenkins credential ID for registry login (optional)
 *   CONFIG_DOCKER_ARGS       — extra args forwarded to `docker run`
 *   CONFIG_PODMAN_ARGS       — extra args forwarded to `podman run` (overrides CONFIG_DOCKER_ARGS on Podman nodes)
 *                              --userns keep-id and -u are injected automatically — do not add them here.
 *
 * Environment exposed to stage scripts:
 *   BUILD_CONTAINER_ID        — running container ID (set for both Docker and Podman)
 *   BUILD_CONTAINER_RUNTIME   — 'docker' or 'podman'
 *   BUILD_CONTAINER_WORKSPACE — workspace path inside the container
 */

// Default `--ulimit nofile` (soft and hard) requested for build containers.
// Capped to the host user's hard limit at runtime — see runInDockerContainer().
@groovy.transform.Field final long DEFAULT_NOFILE_LIMIT = 1048576L

// ─────────────────────────────────────────────────────────────────────────────
// Runtime detection
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Return true when the container runtime on the current node is Podman.
 *
 * 'docker --version' on a Podman shim prints "podman version X.Y.Z".
 * On real Docker it prints "Docker version X.Y.Z, build ...".
 */
boolean isPodmanNode() {
    final int PODMAN_EXIT_SUCCESS = 0
    return sh(script: 'docker --version 2>&1 | grep -qi podman', returnStatus: true) == PODMAN_EXIT_SUCCESS
}

/**
 * Return true when the image is expected to exist only in the node's local
 * image store (name begins with "localhost/").
 *
 * Such images are never pulled from a remote registry and are never given a
 * registry prefix — they must already be present in the local docker/podman
 * images on the node.
 */
boolean isLocalImage(String image) {
    return image.startsWith('localhost/')
}

/**
 * Return true when the image name has no registry host prefix.
 *
 * Podman requires fully-qualified image names — it will not implicitly
 * prepend "docker.io/" the way Docker does.  A name is unqualified when
 * the part before the first '/' contains no '.' or ':' (host indicators).
 */
boolean isUnqualifiedImageName(String image) {
    final int FIRST_PART = 0
    String prefix = image.contains('/') ? image.split('/')[FIRST_PART] : image
    return !prefix.contains('.') && !prefix.contains(':')
}

// ─────────────────────────────────────────────────────────────────────────────
// Scripted container execution (Docker)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Run body with a Docker container started via `docker run` directly.
 *
 * See the module-level comment for the full rationale.  Key points:
 *
 *   - -u flag: the container runs as the host user (uid:gid), ensuring files
 *     created in bind mounts are owned by the Jenkins agent user.
 *
 *   - Host home bind-mount: the host's $HOME (/home/jenkins) is mounted into
 *     the container so the workspace path under /home/jenkins/workspace is
 *     traversable.
 *
 *   - Workspace bind-mount: the Jenkins workspace is mounted at the same
 *     absolute path inside the container so stage scripts see identical paths.
 *
 *   - BUILD_CONTAINER_ID / BUILD_CONTAINER_WORKSPACE are set in the environment
 *     so StageScriptRunner can dispatch scripts via `docker exec`.
 *
 * Must be called from within a node() block.
 */
void runInDockerContainer(String image, String extraArgs, Closure setup, Closure body) {
    String ws          = env.WORKSPACE
    String hostHome    = sh(script: 'echo $HOME', returnStdout: true).trim()
    String hostUid     = sh(script: 'id -u', returnStdout: true).trim()
    String hostGid     = sh(script: 'id -g', returnStdout: true).trim()
    String hostUidGid  = "${hostUid}:${hostGid}"
    String containerId = ''
    // Cap nofile at the host user's hard limit: rootless runtimes (including
    // podman emulating docker on RHEL s390x nodes) cannot raise rlimits above
    // it and fail with "error setting rlimit type 7: operation not permitted".
    String hostNofileHard = sh(script: 'ulimit -Hn', returnStdout: true).trim()
    long nofileLimit = DEFAULT_NOFILE_LIMIT
    if (hostNofileHard.isLong() && hostNofileHard.toLong() < DEFAULT_NOFILE_LIMIT) {
        nofileLimit = hostNofileHard.toLong()
    }
    if (setup) { setup() }
    ws = env.WORKSPACE
    try {
        if (isLocalImage(image)) {
            echo "Using local image (docker), skipping pull: ${image}"
        } else {
            echo "Pulling image (docker): ${image}"
            sh "docker pull '${image}'"
        }

        echo "Starting Docker container: ${image} as user ${hostUidGid}"
        containerId = sh(
            script: """docker run -d --rm \\
                         --init \\
                         -u '${hostUidGid}' \\
                         --ulimit nofile=${nofileLimit}:${nofileLimit} \\
                         --pids-limit -1 \\
                         ${extraArgs} \\
                         -v '${hostHome}:${hostHome}:rw' \\
                         -v '${ws}:${ws}:rw' \\
                         -v '${ws}@tmp:${ws}@tmp:rw' \\
                         '${image}' \\
                         sleep infinity""",
            returnStdout: true
        ).trim()
        echo "Container started: ${containerId}"

        withEnv([
            "BUILD_CONTAINER_ID=${containerId}",
            'BUILD_CONTAINER_RUNTIME=docker',
            "BUILD_CONTAINER_WORKSPACE=${ws}",
        ]) {
            body()
        }
    } finally {
        if (containerId) {
            echo "Stopping Docker container: ${containerId}"
            sh(script: "docker stop '${containerId}'", returnStatus: true)
        }
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Scripted container execution (Podman)
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Run body with a Podman container started via `podman run` directly.
 *
 * See the module-level comment for the full rationale.  Podman-specific
 * additions on top of the Docker approach:
 *
 *   - --userns keep-id:uid=<hostUid>,gid=<hostGid>: rootless Podman uses
 *     subuid/subgid mappings by default.  keep-id maps the calling process
 *     uid/gid to the same uid/gid inside the container's user namespace,
 *     so bind-mounted paths appear with their real host ownership.
 *
 *   - -u <hostUid>:<hostGid>: ensures the container process runs as the
 *     calling host user identity.
 *
 *   - Unqualified image names are prefixed with "docker.io/" because Podman
 *     requires fully-qualified names without a configured unqualified-search
 *     registry.
 *
 * Must be called from within a node() block.
 */
void runInPodmanContainer(String image, String extraArgs, Closure setup, Closure body) {
    String ws          = env.WORKSPACE
    String hostHome    = sh(script: 'echo $HOME', returnStdout: true).trim()
    String hostUid     = sh(script: 'id -u', returnStdout: true).trim()
    String hostGid     = sh(script: 'id -g', returnStdout: true).trim()
    String hostUidGid  = "${hostUid}:${hostGid}"
    String containerId = ''
    if (setup) { setup() }
    ws = env.WORKSPACE
    try {
        if (isLocalImage(image)) {
            echo "Using local image (podman), skipping pull: ${image}"
        } else {
            echo "Pulling image (podman): ${image}"
            sh "podman pull '${image}'"
        }

        echo "Starting Podman container: ${image} as user ${hostUidGid}"
        // The home dir mount provides traversal of the full /home/jenkins path
        // (without it, -w and paths under /home/jenkins fail inside the container).
        // The workspace-specific :rw,z mounts apply the SELinux shared label needed
        // on RHEL 8 enforcing mode.  initializeStage (cleanWs + checkout) must run
        // before podman run so files exist at :z relabel time — files created after
        // the container starts won't have the container label and will be denied.
        containerId = sh(
            script: """podman run -d --rm \\
                         --init \\
                         --userns keep-id:uid=${hostUid},gid=${hostGid} \\
                         -u '${hostUidGid}' \\
                         --pids-limit -1 \\
                         ${extraArgs} \\
                         -v '${hostHome}:${hostHome}:rw' \\
                         -v '${ws}:${ws}:rw,z' \\
                         -v '${ws}@tmp:${ws}@tmp:rw,z' \\
                         '${image}' \\
                         sleep infinity""",
            returnStdout: true
        ).trim()
        echo "Container started: ${containerId}"

        withEnv([
            "BUILD_CONTAINER_ID=${containerId}",
            'BUILD_CONTAINER_RUNTIME=podman',
            "BUILD_CONTAINER_WORKSPACE=${ws}",
        ]) {
            body()
        }
    } finally {
        if (containerId) {
            echo "Stopping Podman container: ${containerId}"
            sh(script: "podman stop '${containerId}'", returnStatus: true)
        }
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Public entry point
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Allocate a node and optionally run inside a container.
 *
 * With CONFIG_DOCKER_IMAGE set:
 *   1. Allocates a node by CONFIG_NODE_LABEL.
 *   2. Runs the optional setup closure before starting the container.
 *      Pass initializeStage() here so cleanWs()+checkout runs first — required
 *      on Podman+SELinux nodes where :z relabels files at bind-mount time and
 *      files created after the container starts won't have the container label.
 *   3. Detects the container runtime (Docker or Podman).
 *   4. Performs registry login if CONFIG_DOCKER_REGISTRY + CONFIG_DOCKER_CREDENTIAL are set.
 *   5. Starts the container via runInDockerContainer or runInPodmanContainer.
 *
 * Without CONFIG_DOCKER_IMAGE:
 *   Allocates a node, runs setup (if any), then body directly.
 *
 * @param setup  Optional closure to run before the container starts. Pass null to skip.
 * @param body   Closure to run inside the container (or on the bare node).
 */
void withBuildAgent(Closure setup = null, Closure body) {
    String nodeLabel = env.CONFIG_NODE_LABEL?.trim() ?: 'worker'
    String image     = env.CONFIG_DOCKER_IMAGE?.trim()

    echo "[withBuildAgent] 020-build: node label → '${nodeLabel}'"
    node(nodeLabel) {
        if (!image) {
            if (setup) { setup() }
            body()
            return
        }

        String registry   = env.CONFIG_DOCKER_REGISTRY?.trim()
        String credential = env.CONFIG_DOCKER_CREDENTIAL?.trim()
        boolean podman    = podmanNode
        String runtime    = podman ? 'podman' : 'docker'

        // Podman requires fully-qualified image names.  Local-only images
        // ("localhost/...") are already qualified and must not be prefixed.
        if (podman && !registry && !isLocalImage(image) && isUnqualifiedImageName(image)) {
            image = 'docker.io/' + image
            echo "Resolved image to fully-qualified name: ${image}"
        }

        // Use podmanArgs on Podman nodes, dockerArgs on Docker nodes.
        String extraArgs = podman
            ? (env.CONFIG_PODMAN_ARGS?.trim() ?: env.CONFIG_DOCKER_ARGS?.trim() ?: '')
            : (env.CONFIG_DOCKER_ARGS?.trim() ?: '')

        echo "Container runtime: ${runtime}  image: ${image}  args: ${extraArgs ?: '(none)'}"

        // Registry login.
        if (registry && credential) {
            withCredentials([usernamePassword(credentialsId: credential,
                                              usernameVariable: 'REG_USER',
                                              passwordVariable: 'REG_PASS')]) {
                sh "${runtime} login '${registry}' -u '${REG_USER}' -p '${REG_PASS}'"
            }
        }

        if (podman) {
            runInPodmanContainer(image, extraArgs, setup, body)
        } else {
            runInDockerContainer(image, extraArgs, setup, body)
        }
    }
}

return this

// Made with Bob

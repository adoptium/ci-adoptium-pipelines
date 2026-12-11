# Configuration File Schema Reference

This document defines the valid schema for all JSON configuration files used by the Adoptium pipeline.
The configuration is split across three file types with clearly separated concerns.

---

## Overview

| File | Location | Purpose |
|---|---|---|
| `adoptium_pipeline_config.json` | repository root | CI-agnostic: active versions, build defaults, repository references |
| `jenkins_job_config.json` | repository root | Jenkins-specific: Jenkinsfile path, timeout, job parameters, log rotation |
| `jenkins_credential_config.json` | repository root | Jenkins-specific: credential IDs for SCM checkouts and per-stage secret injection |
| `configurations/jdkNN_pipeline_config.json` | `configurations/` | Per-version: platform build matrix |

---

## `adoptium_pipeline_config.json`

CI-agnostic top-level configuration. Contains the list of active JDK versions, default build settings, and
repository references that apply regardless of which CI system runs the pipeline.

```json
{
  "activeJdkVersions": [
    { "version": "jdk21", "enabled": true },
    { "version": "jdk17", "enabled": false }
  ],
  "defaultBuildArgs": "--create-jre-image",
  "defaultConfigureArgs": "",
  "defaultVariant": "temurin",
  "configFilePrefix": "configurations/",
  "configFileSuffix": "_pipeline_config.json",
  "repository": {
    "url": "https://github.com/adoptium/ci-adoptium-pipelines.git",
    "branch": "main",
    "buildRepoUrl": "https://github.com/adoptium/temurin-build.git",
    "buildBranch": "master",
    "aqaRepoUrl": "https://github.com/adoptium/aqa-tests.git",
    "aqaBranch": "master"
  }
}
```

### Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `activeJdkVersions` | array of objects | ✅ | Ordered list of JDK versions known to this config repository |
| `activeJdkVersions[].version` | string | ✅ | JDK version identifier, e.g. `"jdk21"`, `"jdk8"` |
| `activeJdkVersions[].enabled` | boolean | ✅ | Whether this version's pipeline should be active (`true`) or skipped (`false`) |
| `defaultBuildArgs` | string | ✅ | Default `--build-args` passed to every platform build unless overridden |
| `defaultConfigureArgs` | string | ✅ | Default `--configure-args` passed to every platform build unless overridden. Empty string means none |
| `defaultVariant` | string | ✅ | Default JVM variant (e.g. `"temurin"`) used when no per-platform variant is specified |
| `configFilePrefix` | string | ✅ | Path prefix prepended to version name when locating per-version config files. Typically `"configurations/"` |
| `configFileSuffix` | string | ✅ | Path suffix appended to version name. Typically `"_pipeline_config.json"` |
| `repository` | object | ✅ | Repository references for pipeline code and build tooling |
| `repository.url` | string | ✅ | Git URL of the CI pipeline repository |
| `repository.branch` | string | ✅ | Branch of the CI pipeline repository to check out |
| `repository.buildRepoUrl` | string | ✅ | Git URL of the temurin-build repository |
| `repository.buildBranch` | string | ✅ | Branch of the temurin-build repository |
| `repository.aqaRepoUrl` | string | ✅ | Git URL of the aqa-tests repository |
| `repository.aqaBranch` | string | ✅ | Branch of the aqa-tests repository |

---

## `jenkins_job_config.json`

Jenkins-specific configuration. Contains two groups: **job-creation settings** (`jenkinsfilePath`, `pipelineTimeoutHours`, `deployments[].jobConfiguration`) used by the seed job only; and **agent-selection settings** (`stageAgentLabels`) read at build runtime by `ConfigHelper.generateJenkinsConfig()` to resolve which node each stage runs on.

> For a full annotated example and a description of how each section is consumed, see [CODE_CONFIG_SEPARATION.md §2](./CODE_CONFIG_SEPARATION.md#2-jenkins_job_configjson--jenkins-specific-job-and-agent-settings).

```json
{
  "pipelineBaseFolder": "Adoptium_Pipelines",
  "jenkinsfilePath": "ci/jenkins/Jenkinsfile.declarative",
  "pipelineTimeoutHours": 8,
  "stageAgentLabels": {
    "__any__":               "ci.role.worker",
    "010-initialize":         "ci.role.worker",
    "020-build":              "ci.role.build&&sw.os.{os}&&hw.arch.{arch}&&{additionalNodeLabels}",
    "030-internal-code-sign": "eclipse-codesign",
    "040-assemble-images":    "ci.role.build&&sw.os.{os}&&hw.arch.{arch}",
    "060-post-build-code-sign": "ci.role.worker",
    "070-installer":          "ci.role.build&&sw.os.{os}&&hw.arch.{arch}",
    "080-code-sign-installer": "ci.role.worker",
    "090-sbom-sign":          "ci.role.worker",
    "100-digital-artifact-sign": "ci.role.worker",
    "110-verify-signing":     "ci.role.worker",
    "120-validate-sbom":      "ci.role.build&&sw.os.{os}&&hw.arch.{arch}",
    "130-smoke-tests":        "ci.role.test&&sw.os.{os}&&hw.arch.{arch}",
    "140-aqa-tests":          "ci.role.test&&hw.arch.{arch}",
    "150-tck-tests":          "ci.role.test&&hw.arch.{arch}",
    "190-publish":            "ci.role.worker",
    "200-reproducible-compare": "ci.role.build&&sw.os.{os}&&hw.arch.{arch}"
  },
  "deployments": [
    {
      "name": "release",
      "folder": "release",
      "description": "Production release pipeline",
      "jobConfiguration": {
        "defaultParameters": {
          "VARIANT": "temurin",
          "CLEAN_WORKSPACE_AFTER_STAGE": true,
          "CREATE_SBOM": true,
          "RUN_TESTS": true,
          "ENABLE_INSTALLERS": true,
          "SIGN_ARTIFACTS": true,
          "PUBLISH_ARTIFACTS": false,
          "RUN_REPRODUCIBLE_COMPARE": false,
          "RELEASE_TYPE": "RELEASE"
        },
        "logRotation": {
          "daysToKeep": 30,
          "numToKeep": 50,
          "artifactDaysToKeep": 7,
          "artifactNumToKeep": 10
        }
      },
      "authorization": {
        "inheritParent": false,
        "permissions": [
          { "permission": "Job/Build",     "grantee": "AdoptOpenJDK*build" },
          { "permission": "Job/Cancel",    "grantee": "AdoptOpenJDK*build" },
          { "permission": "Job/Configure", "grantee": "AdoptOpenJDK*build" },
          { "permission": "Job/Read",      "grantee": "AdoptOpenJDK*build" },
          { "permission": "Job/Workspace", "grantee": "AdoptOpenJDK*build" },
          { "permission": "Run/Update",    "grantee": "AdoptOpenJDK*build" },
          { "permission": "Job/Read",      "grantee": "eclipse-temurin-bot" }
        ]
      },
      "triggers": [
        { "type": "detect-ga-tag", "cronSchedule": "H * * * *" }
      ]
    },
    {
      "name": "beta",
      "folder": "beta",
      "description": "EA/beta and weekly HEAD development pipeline",
      "jobConfiguration": {
        "defaultParameters": {
          "VARIANT": "temurin",
          "CLEAN_WORKSPACE_AFTER_STAGE": true,
          "CREATE_SBOM": true,
          "RUN_TESTS": true,
          "ENABLE_INSTALLERS": true,
          "SIGN_ARTIFACTS": true,
          "PUBLISH_ARTIFACTS": true,
          "RUN_REPRODUCIBLE_COMPARE": false,
          "RELEASE_TYPE": "WEEKLY"
        },
        "logRotation": {
          "daysToKeep": 250,
          "numToKeep": 60,
          "artifactDaysToKeep": 250,
          "artifactNumToKeep": 2
        }
      },
      "triggers": [
        { "type": "detect-build-tag-for-github-release", "cronSchedule": "H 20 * * *" },
        { "type": "weekly-head",                         "cronSchedule": "H 7 * * 6" }
      ]
    }
  ]
}
```

> The example shows two deployments: `release` sets an `authorization` block (restricted ACLs, parent permissions not inherited) and a single trigger; `beta` omits `authorization` (inherits the parent folder's permissions) and declares two triggers. Both `authorization` and `triggers` are optional per deployment. The migration tool does not generate either — add them by hand after generation.

### Extended Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `jenkinsfilePath` | string | ✅ | Relative path within the pipeline repository to the Jenkinsfile |
| `pipelineTimeoutHours` | integer | ☑️ default `8` | Maximum wall-clock hours a platform build pipeline run is allowed before Jenkins aborts it. Applied as a job-level `buildTimeoutWrapper` (Build Timeout plugin) by the Job DSL when the platform build job is created or regenerated. |
| `stageAgentLabels` | object | ✅ | Map of **stage ID** → label template. Keys must match stage IDs from `scripts/stages/pipeline-stages.json` (e.g. `"020-build"`, `"130-smoke-tests"`). `{os}` and `{arch}` placeholders are resolved at build runtime to `sw.os.*` / `hw.arch.*` values. `{additionalNodeLabels}` is replaced with the platform's `additionalNodeLabels` (from `jdkNN_pipeline_config.json`); when the platform has none, the placeholder and its adjacent `&&` are removed. Only stages whose template contains `{additionalNodeLabels}` receive those labels. The special key `__any__` sets the fallback label for any stage not explicitly listed; also used for launch-pipeline worker stages that require `python3`; defaults to `ci.role.worker` if absent. |
| `deployments` | array | ☑️ | List of deployment descriptors. Each deployment gets its own Jenkins folder with independent jobs, triggers, and security. When absent the seed job creates a single set of jobs directly under `pipelineBaseFolder`. |
| `deployments[].name` | string | ✅ | Logical name for the deployment (e.g. `"release"`, `"beta"`). Used in job descriptions and trigger parameter values. |
| `deployments[].folder` | string | ✅ | Subfolder name created under `pipelineBaseFolder` (e.g. `"release"` → `pipelineBaseFolder/release/`). |
| `deployments[].description` | string | ☑️ | Human-readable description shown on the Jenkins folder. |
| `deployments[].jobConfiguration` | object | ✅ | Jenkins job settings for this deployment (seed job only). Each deployment declares its own complete set — there is no shared base to inherit from. |
| `deployments[].jobConfiguration.defaultParameters` | object | ✅ | Default values for all Jenkins build parameters created for this deployment's launch and trigger jobs. Keys are the stage-param names defined in `scripts/stages/*.params.json`. |
| `deployments[].jobConfiguration.logRotation` | object | ✅ | Jenkins log/artifact retention policy for this deployment's jobs. |
| `deployments[].jobConfiguration.logRotation.daysToKeep` | integer | ✅ | Number of days to retain build logs |
| `deployments[].jobConfiguration.logRotation.numToKeep` | integer | ✅ | Maximum number of build records to retain |
| `deployments[].jobConfiguration.logRotation.artifactDaysToKeep` | integer | ✅ | Number of days to retain build artifacts |
| `deployments[].jobConfiguration.logRotation.artifactNumToKeep` | integer | ✅ | Maximum number of builds whose artifacts are retained |
| `deployments[].authorization` | object | ☑️ | Jenkins folder-level security ACLs. Omit to inherit from the parent folder. |
| `deployments[].authorization.inheritParent` | boolean | ☑️ default `true` | When `false`, disables ACL inheritance from the parent folder and applies only the listed permissions. |
| `deployments[].authorization.permissions` | array | ☑️ | List of `{ "permission": "Job/Build", "grantee": "group-or-user" }` entries. |
| `deployments[].triggers` | array | ☑️ | List of automated trigger descriptors for this deployment. Each entry: `{ "type": "<trigger-stem>", "cronSchedule": "<cron>" }`. See `docs/TRIGGER_ARCHITECTURE.md` for supported types. |
| `deployments[].triggers[].type` | string | ✅ | Trigger type stem; must match a `type` in `trigger_config.json`. |
| `deployments[].triggers[].cronSchedule` | string | ✅ | Jenkins cron expression for the generated `Trigger_<type>` job (e.g. `"H 20 * * *"`). There is no default — the seed fails if it is missing. Plain-string entries are not accepted. |

---

## `jenkins_credential_config.json`

Jenkins-specific credential configuration. Contains Jenkins credential IDs for SCM checkouts (pipelines
repository and config repository) as well as per-stage secret injection used by `CredentialHelper`.

This file is the single home for all Jenkins credential IDs — credential IDs must never appear in the
CI-agnostic `adoptium_pipeline_config.json`.

```json
{
  "pipelineRepoCredentialsId": "github-pipelines-credential",
  "configRepoCredentialsId":   "github-config-repo-credential",
  "jenkinsApiCredentialsId":   "jenkins-api-token",
  "credentials": {
    "GITHUB_TOKEN": {
      "type": "string",
      "credentialId": "github-token",
      "description": "GitHub PAT for authenticated git HTTPS operations. Injected into every stage via ALL_STAGES."
    },
    "DOCKER_REGISTRY_CREDENTIAL": {
      "type": "usernamePassword",
      "credentialId": "my-registry-credential",
      "usernameEnvVar": "REGISTRY_USER",
      "passwordEnvVar": "REGISTRY_PASS",
      "description": "Registry login for build images"
    }
  },
  "stageCredentials": {
    "ALL_STAGES": ["GITHUB_TOKEN"],
    "020-build":   ["DOCKER_REGISTRY_CREDENTIAL"]
  }
}
```

### Fields (credential config)

| Field | Type | Required | Description |
|---|---|---|---|
| `pipelineRepoCredentialsId` | string | ☑️ optional | Jenkins credentials ID used to check out the `ci-adoptium-pipelines` repository. Empty string or absent for public repos |
| `configRepoCredentialsId` | string | ☑️ optional | Jenkins credentials ID used to check out the vendor config repository itself. Recommended even for public repos to avoid GitHub rate-limiting on unauthenticated git access |
| `jenkinsApiCredentialsId` | string | ✅ **required** for `detect-ga-tag` | Jenkins **Username with password** credential whose username is a Jenkins service account and password is its API token. Used by `Jenkinsfile.trigger` to query build history before triggering a GA release, preventing duplicate triggers. The job fails immediately if this is absent when `detect-ga-tag` runs |
| `credentials` | object | ☑️ optional | Map of credential name → definition. Names are arbitrary identifiers used in `stageCredentials` |
| `credentials[name].type` | string | ✅ | One of `string`, `usernamePassword`, `sshUserPrivateKey`, `file` |
| `credentials[name].credentialId` | string | ✅ | Jenkins credential store ID |
| `credentials[name].description` | string | ☑️ optional | Human-readable note — not used by the pipeline |
| `credentials[name].envVar` | string | ☑️ `string` only | Env var name the secret is injected into. Defaults to the credential key name. Use this to inject the same well-known name (e.g. `GITHUB_TOKEN`) from different Jenkins credentials in different stages — see precedence rules below |
| `credentials[name].usernameEnvVar` | string | ☑️ `usernamePassword` only | Env var receiving the username (default: `<NAME>_USER`) |
| `credentials[name].passwordEnvVar` | string | ☑️ `usernamePassword` only | Env var receiving the password (default: `<NAME>_PASS`) |
| `credentials[name].keyFileEnvVar` | string | ☑️ `sshUserPrivateKey` only | Env var receiving the key file path (default: `<NAME>_KEYFILE`) |
| `credentials[name].fileEnvVar` | string | ☑️ `file` only | Env var receiving the file path (default: `<NAME>_FILE`) |
| `stageCredentials` | object | ☑️ optional | Map of stage ID → list of credential names to inject. The special key `ALL_STAGES` injects into every stage |

#### `envVar` precedence rules for `string` credentials

When multiple credentials resolve to the same `envVar` name for a single stage:

- **Stage-specific beats ALL_STAGES** — if a credential listed directly under a stage ID (e.g. `"190-publish"`) resolves to the same `envVar` as one listed under `ALL_STAGES`, the stage-specific credential wins. The `ALL_STAGES` entry is silently suppressed for that stage only; other stages still receive it normally.
- **Two stage-specific entries with the same `envVar` is an error** — `load-jenkins-credential-config.py` will reject this at config-load time with a clear error message. This prevents ambiguous bindings.

Example — use a higher-privilege PAT only in the publish stage:

```json
{
  "credentials": {
    "GENERAL_PAT": {
      "type": "string",
      "credentialId": "general-github-pat",
      "envVar": "GITHUB_TOKEN"
    },
    "PUBLISH_PAT": {
      "type": "string",
      "credentialId": "publish-github-pat",
      "envVar": "GITHUB_TOKEN"
    }
  },
  "stageCredentials": {
    "ALL_STAGES":   ["GENERAL_PAT"],
    "190-publish":   ["PUBLISH_PAT"]
  }
}
```

In this config: every stage receives `GITHUB_TOKEN` from `general-github-pat`, except `190-publish` which receives `GITHUB_TOKEN` from `publish-github-pat` (`GENERAL_PAT` is suppressed for that stage).

---

## `configurations/jdkNN_pipeline_config.json`

Per-version platform build matrix. One file per JDK version, named `jdk8_pipeline_config.json`,
`jdk21_pipeline_config.json`, etc.

```json
{
  "version": "jdk21",
  "buildConfigurations": {
    "x86-64_linux": {
      "os": "linux",
      "arch": "x64",
      "dockerImage": "adoptopenjdk/centos7_build_image",
      "dockerArgs": "--platform linux/amd64",
      "podmanArgs": "",
      "dockerFile": "pipelines/build/dockerFiles/cuda.dockerfile",
      "dockerRegistry": "https://adoptium.azurecr.io",
      "dockerCredential": "bbb9fa70-a1de-4853-b564-5f02193329ac",
      "crossCompile": "aarch64",
      "additionalNodeLabels": "sw.os.centos.7",
      "cleanWorkspaceAfterBuild": true,
      "configureArgs": "--enable-dtrace",
      "buildArgs": "--create-jre-image"
    }
  }
}
```

### Top-level fields

| Field | Type | Required | Description |
|---|---|---|---|
| `version` | string | ✅ | JDK version identifier, e.g. `"jdk21"`, `"jdk8"` |
| `buildConfigurations` | object | ✅ | Map of platform name → platform build configuration. Key follows the aqa-tests `PLATFORM_MAP` naming convention: `{arch}_{os}` with hyphens for compound words (e.g. `"x86-64_linux"`, `"aarch64_mac"`). See `LABEL_SCHEMA.md` for the full mapping table |

### `buildConfigurations` platform entry fields

Each key in `buildConfigurations` is a platform name (e.g. `"x86-64_linux"`) whose value is a platform
configuration object with the following fields.

#### Flat values

Each vendor has its own configuration repository, so every field is a plain value for a single variant.
Variant-keyed objects are not supported — see [Flat values (single variant)](#flat-values-single-variant).

#### Required fields

| Field | Type | Required | Description |
|---|---|---|---|
| `os` | string | ✅ | Target operating system. Known values: `"linux"`, `"mac"`, `"windows"`, `"aix"`, `"solaris"`, `"alpine-linux"` |
| `arch` | string | ✅ | Target CPU architecture. Known values: `"x64"`, `"aarch64"`, `"ppc64"`, `"ppc64le"`, `"s390x"`, `"arm"` (32-bit), `"x86-32"`, `"riscv64"`, `"sparcv9"` |

#### Optional fields

| Field | Type | Description |
|---|---|---|
| `dockerImage` | string | Docker image used for the build. Omit for bare-metal builds |
| `dockerArgs` | string | Extra arguments passed to `docker run`, e.g. `"--platform linux/arm/v7"`. User/UID flags (`-u`) are injected automatically |
| `podmanArgs` | string | Extra arguments passed to `podman run` when Podman is used instead of Docker. User mapping (`--userns keep-id` and `-u`) is injected automatically |
| `dockerFile` | string | Path to a custom Dockerfile, relative to the build repository root. Only present when a non-default image build is required |
| `dockerRegistry` | string | Registry URL used to pull the `dockerImage`, e.g. `"<https://adoptium.azurecr.io>"` |
| `dockerCredential` | string | Jenkins credentials ID used to authenticate with `dockerRegistry` |
| `crossCompile` | string | Host architecture used as the cross-compilation toolchain host. E.g. `"aarch64"` when building arm32, `"x64"` when cross-compiling aarch64 Windows, `"qemustatic"` for RISC-V via QEMU |
| `additionalNodeLabels` | string | Extra Jenkins node label expression added to stage agent labels through the `{additionalNodeLabels}` placeholder in `stageAgentLabels`. Values **must** use the `sw.*` / `hw.*` / `ci.*` label schema (e.g. `sw.tool.xcode.15_0_1`, `sw.os.windows.2022&&sw.tool.vs.2022`). See `LABEL_SCHEMA.md` for the full token migration table |
| `cleanWorkspaceAfterBuild` | boolean | When `true`, the workspace is wiped after a successful build. Typically set on resource-constrained agents (e.g. AIX). Defaults to `false` when absent |
| `configureArgs` | string | Arguments appended to the OpenJDK `configure` invocation |
| `buildArgs` | string | Arguments passed to the temurin-build `makejdk-any-platform.sh` script |

---

## Flat values (single variant)

Each vendor has its own configuration repository, so `buildConfigurations` entries hold the values for
exactly one variant, as plain `"property": value` pairs:

```json
"configureArgs": "--enable-dtrace"
```

Variant-keyed objects such as `{ "temurin": "...", "openj9": "..." }` are **not supported**.
`load-pipeline-config-json.py` exits with an error if `buildArgs`, `configureArgs`, `dockerImage`,
`dockerFile` or `additionalNodeLabels` is an object.  To convert legacy Groovy configs, run
`tools/migrate-groovy-pipeline-configs.py --variant <variant>`, which keeps the chosen variant's
value (falling back to a `"default"` entry) and drops properties that have no value for it.

---

## Platform naming convention

Platform keys in `buildConfigurations` follow the aqa-tests `PLATFORM_MAP` convention:
`{arch}_{os}` using hyphens within compound segments (not camelCase).

> **Note:** the `os` and `arch` *field values* inside each entry retain their
> existing temurin-build identifiers and do **not** change.  Only the map *key*
> uses the new format.  See [`LABEL_SCHEMA.md`](./LABEL_SCHEMA.md) for the full
> mapping from old camelCase keys to new keys.

| Platform key         | `arch` field value | `os` field value |
|----------------------|--------------------|------------------|
| `x86-64_linux`       | `x64`              | `linux`          |
| `x86-64_mac`         | `x64`              | `mac`            |
| `x86-64_windows`     | `x64`              | `windows`        |
| `x86-32_windows`     | `x86-32`           | `windows`        |
| `x86-64_alpine-linux`| `x64`              | `alpine-linux`   |
| `aarch64_linux`      | `aarch64`          | `linux`          |
| `aarch64_mac`        | `aarch64`          | `mac`            |
| `aarch64_windows`    | `aarch64`          | `windows`        |
| `aarch64_alpine-linux`| `aarch64`         | `alpine-linux`   |
| `arm_linux`          | `arm`              | `linux`          |
| `ppc64_aix`          | `ppc64`            | `aix`            |
| `ppc64le_linux`      | `ppc64le`          | `linux`          |
| `s390x_linux`        | `s390x`            | `linux`          |
| `riscv64_linux`      | `riscv64`          | `linux`          |
| `sparcv9_solaris`    | `sparcv9`          | `solaris`        |
| `x86-64_solaris`     | `x64`              | `solaris`        |

---

## Config file resolution

The pipeline resolves per-version config files using fields from `adoptium_pipeline_config.json`:

```text
{configFilePrefix}{version}{configFileSuffix}
→ configurations/jdk21_pipeline_config.json
```

Only versions listed in `activeJdkVersions` with `"enabled": true` are processed.

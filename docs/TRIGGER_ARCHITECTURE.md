# Trigger Architecture

This document describes the CI-agnostic trigger system that detects upstream
OpenJDK tag events and automatically fires the appropriate build pipeline.

---

## Three-Layer Model

```text
Layer 0: Trigger Definitions (CI-agnostic JSON in config-repo)
  trigger_config.json      — what versions to watch, patterns, repo URLs
  jenkins_job_config.json  — deployments[], pipelineBaseFolder

Layer 1b: CI Orchestration (Jenkins-specific)
  Jenkinsfile.trigger      — scheduling, dedup policy, Jenkins API calls, build() trigger

Layer 2: Trigger Scripts (CI-agnostic Bash)
  scripts/triggers/        — pure detection logic; no Jenkins calls
  config-repo/vendor-triggers/  — vendor overrides or additions
```

The Layer 2 scripts are locally executable and CI-agnostic. All Jenkins-specific
logic (cron scheduling, build history queries, `build()` calls) lives exclusively
in `Jenkinsfile.trigger`.

---

## Trigger Types

### `detect-build-tag-for-github-release`

Detects the latest upstream build tag matching `buildTagPattern` on `monitorRepo`,
derives the expected published release tag using `publishNameMap` and
`targetReleaseTagMap`, and checks whether it already exists on `targetRepo`
(GitHub or GitHub Enterprise releases API).

**Dedup policy:** guided by `"dedupBuildType": "NONE"` in the trigger result. The script itself checks `targetRepo` — if `shouldTrigger=true` the CI layer triggers directly. No Jenkins history check is needed.

### `detect-ga-tag`

Detects the latest upstream GA tag matching `gaTagPattern` on `monitorRepo`,
finds the upstream build tag at the same commit SHA, then expands `buildTagPattern`
(an exact tag-name template containing `{gaBuildTag}`, e.g. `{gaBuildTag}_adopt`) with it to
get the mirror build tag, which must exist on `monitorRepo`.

**Dedup policy:** guided by `"dedupBuildType": "NOT_ALREADY_BUILT"` in the trigger result. Handled entirely in `Jenkinsfile.trigger` — queries Jenkins build history for an existing completed or in-progress build with matching `SCM_REF`. `IN_PROGRESS` or `ALREADY_BUILT` → skip. `NOT_FOUND` → trigger. This covers the window between a completed private build and manual publish.

### `weekly-head` (Moved to Vendor Triggers)

No detection — unconditionally triggers a HEAD build on a weekly cron.
**Dedup policy:** guided by `"dedupBuildType": "NONE"`. No dedup needed (idempotent by design).

### Vendor types & Extensibility

All trigger scripts (whether core or vendor-defined) are governed by the same unified `trigger-result.json` contract. This decouples the detection script from hardcoded CI pipeline logic, allowing vendors to easily specify their own custom trigger/dedup combinations.

---

## Launch job parameters: deployment defaults plus overrides

A trigger does **not** build a full parameter set for the launch job
(`Build_openjdk<N>_launch`). `triggerLaunchJob()` in
[`ci/jenkins/Jenkinsfile.trigger`](../ci/jenkins/Jenkinsfile.trigger) calls
`build()` with only a small set of **overrides**. Every other parameter takes the
**default baked into the launch job** for that deployment.

| Source | Parameters | Where it is defined |
|---|---|---|
| **Deployment defaults** (baked in when the seed job generates the launch job) | All stage parameters, e.g. `RUN_TESTS`, `ENABLE_TCK`, `CREATE_SBOM`, `SIGN_ARTIFACTS`, `PUBLISH_ARTIFACTS`, `ENABLE_INSTALLERS`, `VARIANT`, `CLEAN_WORKSPACE_AFTER_STAGE` | `jobConfiguration.defaultParameters` of the deployment in `jenkins_job_config.json`. A parameter not listed there falls back to the `default` in its stage's `<stage>.params.json` |
| **Trigger overrides** (sent on every trigger run) | `GROUP_UID`, `RELEASE_TYPE`, `PLATFORMS` | Computed by the trigger |
| **Trigger overrides** (sent only when applicable) | `SCM_REF`, `OVERRIDE_PUBLISH_NAME` | Present in the trigger script's `trigger-result.json` |
| **Trigger overrides** (sent only when suppressed) | `RUN_TESTS=false`, `ENABLE_TCK=false` | `suppressTestingConditions` of the version entry (see below) |
| **Trigger overrides** (static) | Any `name`/`value` pair | `triggerParams` at trigger and/or version level. If a name matches another override, the `triggerParams` value wins |

Consequences:

- Changing a default for triggered builds (for example enabling `ENABLE_TCK`) is
  done in the deployment's `jobConfiguration.defaultParameters` in
  `jenkins_job_config.json`, **not** in `trigger_config.json`. The seed job must
  be re-run for it to take effect, because defaults are baked in at job-generation
  time.
- A trigger can only turn `RUN_TESTS` / `ENABLE_TCK` **off**. It never sends
  `true`; it either sends `false` (suppressed) or sends nothing and the deployment
  default applies.
- `RUN_TESTS` and `ENABLE_TCK` are deliberately not sent unless suppressed. Jenkins
  lists explicitly passed parameters outside their declared group, so sending them
  every time would move them out of the "Stage Selections" group in the build
  sidebar.
- The trigger logs the exact overrides it sends, for example:
  `Triggering <job> with its default launch parameters, overridden by: [GROUP_UID=..., RELEASE_TYPE=WEEKLY, PLATFORMS=all, ENABLE_TCK=false, SCM_REF=...]`.
  Anything not listed in that line comes from the deployment defaults.

---

## `trigger_config.json` Schema

```json
{
  "triggers": [
    {
      "type": "<trigger-type-stem>",
      "triggerParams": [
        { "name": "BUILD_REF", "value": "master" },
        { "name": "AQA_REF", "value": "master" }
      ],
      "versions": [
        {
          "version":             "jdk21",
          "monitorRepo":         "https://github.com/adoptium/jdk21u.git",
          "targetRepo":          "https://github.com/adoptium/temurin21-binaries",
          "buildTagPattern":     "jdk-21\\..+_adopt$",
          "gaTagPattern":        "jdk-21\\..+-ga$",
          "publishNameMap":      "s/_adopt$/-ea/",
          "targetReleaseTagMap": "s/$/-beta/",
          "exclude_platforms": ["s390x_linux"],
          "suppressTestingConditions": [
            {
              "match": {
                "params": { "RELEASE_TYPE": "WEEKLY" },
                "window": {
                  "event":      "OPENJDK_RELEASE_DAY",
                  "daysBefore": 0,
                  "daysAfter":  7
                }
              },
              "suppress": "TESTS"
            }
          ],
          "enabled": true
        }
      ]
    }
  ]
}
```

> **Schedule:** trigger schedules are not configured here. Each deployment's
> `triggers` entry in `jenkins_job_config.json` must set `type` and `cronSchedule`
> (mandatory); the seed fails if `cronSchedule` is missing.

### Field reference

| Field | Used in | Required | Default when absent | Description |
|---|---|---|---|---|
| `monitorRepo` | all detect types | yes | — | Git repository URL to watch for tags |
| `buildTagPattern` | `detect-build-tag-*`, `detect-ga-tag` | no | `detect-build-tag-*`: version-derived (see below); `detect-ga-tag`: `{gaBuildTag}_adopt` | `detect-build-tag-*`: ERE regular expression to match the build tag. `detect-ga-tag`: **not a regular expression** — exact tag-name template that must contain `{gaBuildTag}`, replaced by the upstream build tag found at the GA commit (e.g. `{gaBuildTag}_adopt` → `jdk-21.0.5+11_adopt`) |
| `gaTagPattern` | `detect-ga-tag` | no | `.*-ga$` | ERE regular expression to match the GA tag |
| `publishNameMap` | `detect-build-tag-*` | yes | — | `sed` expression: detected tag → publish name |
| `targetReleaseTagMap` | `detect-build-tag-*` | yes | — | `sed` expression: publish name → release tag checked on `targetRepo` |
| `targetRepo` | `detect-build-tag-*` | yes | — | GitHub/GHE releases repository to check for published assets |
| `platforms` | all | no | `all` | List of platform names (keys of the version's `targetConfigurations`) to build when this trigger fires, e.g. `["x86-64_linux", "aarch64_linux"]`. Absent or empty → every active platform. Unknown names fail the launch job's "Determine Platforms" stage |
| `exclude_platforms` | all | no | `[]` | List of platform names to remove from the launched set. Launched platforms = `platforms` (or every active platform when `platforms` is absent) minus `exclude_platforms`, e.g. `["s390x_linux"]` builds "all" except s390x. The result is sent to the launch job as a comma-separated `PLATFORMS` value. The active platform list is read from `config-repo/configurations/jdk<N>_pipeline_config.json` (`targetConfigurations`). Names that are not active platforms are ignored with a warning; if nothing is left the trigger run fails |
| `suppressTestingConditions` | all | no | `[]` (never suppress) | List of `{ match, suppress }` entries; matching entries force `RUN_TESTS` (`TESTS`) or `ENABLE_TCK` (`TCK`) to false |
| `triggerParams` | all | no | `[]` / `{}` | Optional list of `{ name, value }` / `{ key, value }` objects or key-value map of static launch job parameter **overrides**. Can be specified at the trigger level and/or version level. Parameters not listed here keep the deployment defaults |
| `enabled` | all | yes | — | Set `false` to disable this version without removing it |

### `buildTagPattern` defaults (`detect-build-tag-*`)

When `buildTagPattern` is omitted, `trigger-utils.py default-build-tag-pattern` derives:

- `jdk8` → `jdk8u.+_adopt$`
- all others → `jdk-<N>[\\.+].+_adopt$`

Explicitly setting `buildTagPattern` is always preferred — it removes the
version-number-branching logic from the script and makes the pattern auditable.

### `suppressTestingConditions`

A list of independent entries. Each entry has a **match** (when it applies) and
an **action** (`suppress`). No assumption is made about which parameters a
trigger has — matching only uses what the entry specifies.

```json
{
  "match": {                              // optional — omitted or {} matches unconditionally
    "params": {                           // optional — all listed params must match (AND)
      "RELEASE_TYPE": "WEEKLY",           //   case-insensitive equality, or "regex:<re>" (unanchored)
      "PLATFORMS":    "regex:^x64"
    },
    "window": {                           // optional — today (UTC) must fall inside this window
      "event":      "OPENJDK_RELEASE_DAY",
      "daysBefore": 0,
      "daysAfter":  7
    }
  },
  "suppress": "TESTS"                     // required — "TESTS" or "TCK"
}
```

#### Evaluation

1. Each entry is evaluated on its own. `params` entries and `window` (when
   present) are ANDed together; an empty/absent `match` is a direct match.
2. Every entry that matches contributes its `suppress` action.
3. The contributed actions are combined with OR, where `TESTS` trumps `TCK`.

| Resulting action | Effect on the launch job |
|---|---|
| `TESTS` | `RUN_TESTS=false` is sent as an override — skips both `140-aqa-tests` and `150-tck-tests` |
| `TCK` | `ENABLE_TCK=false` is sent as an override — only `150-tck-tests` is skipped; `140-aqa-tests` still runs |
| none | Neither is sent; the deployment defaults apply (see [Launch job parameters](#launch-job-parameters-deployment-defaults-plus-overrides)) |

To express OR between match alternatives, add another entry with the same
`suppress` action (or use a `regex:` value).

**Fail-safe rules** — each of these causes the offending entry or match to be
ignored (testing is **not** suppressed by it), with a warning in the build log:

- entry is not an object, has keys other than `match`/`suppress`, or `suppress`
  is missing or not `TESTS`/`TCK`
- `match` has keys other than `params`/`window`
- a `params` name is not present in the effective params (never matches)
- `window.event` is not a known event (never matches)

The effective params are the deployment defaults plus the trigger's
`RELEASE_TYPE`.

Example — never run TCK, and skip all tests for weekly builds around release day:

```json
"suppressTestingConditions": [
  { "suppress": "TCK" },
  {
    "match": {
      "params": { "RELEASE_TYPE": "WEEKLY" },
      "window": { "event": "OPENJDK_RELEASE_DAY", "daysBefore": 0, "daysAfter": 7 }
    },
    "suppress": "TESTS"
  }
]
```

Built-in `event` names:

| Name | Resolves to |
|---|---|
| `OPENJDK_RELEASE_DAY` | 3rd Tuesday of the current UTC month |

---

## GROUP_UID for trigger-launched builds

When a trigger fires the launch job it passes a **deterministic, human-readable
`GROUP_UID`** that encodes the trigger source. Any downstream build job can
therefore be traced back to exactly which trigger, version, and tag produced it
without consulting Jenkins history.

### Format

```text
trigger-<type-slug>-<version>-<scmRef-or-date>
```

| Segment | Source | Notes |
|---|---|---|
| `trigger` | Literal prefix | Distinguishes trigger-sourced IDs from manually-launched ones (which auto-generate `group-<timestamp>-<random>`) |
| `<type-slug>` | `TRIGGER_TYPE` parameter with the leading `detect-` stripped | `ga-tag`, `build-tag`, `weekly-head`; other chars → `-` |
| `<version>` | `versionConfig.version` | e.g. `jdk21`, `jdk8` |
| `<scmRef-or-date>` | `triggerResult.scmRef` when non-empty; otherwise UTC `yyyyMMdd` of the trigger run | Non-alphanumeric chars in scmRef → `-` |

### Examples

| Trigger type | Version | scmRef | GROUP_UID produced |
|---|---|---|---|
| `detect-ga-tag` | `jdk21` | `jdk-21.0.13+7_adopt` | `trigger-ga-tag-jdk21-jdk-21.0.13+7_adopt` |
| `detect-ga-tag` | `jdk8` | `jdk8u452-b09_adopt` | `trigger-ga-tag-jdk8-jdk8u452-b09_adopt` |
| `detect-build-tag-for-github-release` | `jdk21` | `jdk-21.0.13+7_adopt` | `trigger-build-tag-jdk21-jdk-21.0.13+7_adopt` |
| `detect-build-tag-for-github-release` | `jdk28` | `jdk-28+5_adopt` | `trigger-build-tag-jdk28-jdk-28+5_adopt` |
| `weekly-head` | `jdk27` | *(empty — HEAD build)* | `trigger-weekly-head-jdk27-20250601` |
| Manual launch | any | any | *(not supplied; launcher auto-generates `group-<timestamp>-<random>`)* |

### Design properties

- **Deterministic** — re-detecting the same tag produces the same GROUP_UID,
  making the group trivially de-duplicatable without extra state.
- **Human-readable** — the trigger source and JDK version are immediately
  visible in any build sidebar or log.
- **Date fallback for HEAD builds** — `weekly-head` has no scmRef (it builds
  HEAD); the UTC date gives a stable, readable identifier per calendar day.
- **No collision with manual launches** — manual launches that do not supply
  `GROUP_UID` keep their random `group-<timestamp>-<random>` form and are
  clearly distinguishable from trigger-sourced IDs.

### Implementation

`GROUP_UID` is constructed by `buildTriggerGroupId()` in
[`ci/jenkins/Jenkinsfile.trigger`](../ci/jenkins/Jenkinsfile.trigger) and
forwarded as the `GROUP_UID` parameter when `triggerLaunchJob()` calls
`build()`. The launch job's `resolveGroupUid()` function (in
[`ci/jenkins/Jenkinsfile.launch`](../ci/jenkins/Jenkinsfile.launch)) already
honours a supplied `GROUP_UID` parameter, so no changes are required there.

---

## GitHub Enterprise Support

The `check-github-release-asset` command in `trigger-utils.py` automatically
detects whether `targetRepo` is github.com or GitHub Enterprise:

- `https://github.com/org/repo` → `https://api.github.com/repos/org/repo/...`
- `https://github.ibm.com/org/repo` → `https://github.ibm.com/api/v3/repos/org/repo/...`

No extra configuration is needed — the URL hostname drives the API path.
`GITHUB_TOKEN` is used for authentication on both variants.

---

## `vendor-triggers/` Extension Pattern

Vendor trigger scripts follow the same resolution order as stage scripts:

```text
1. config-repo/vendor-triggers/<type>.sh   ← vendor override or addition
2. scripts/triggers/<type>.sh              ← default (core pipeline repo)
3. not found → error
```

### Adding a new trigger type

1. Create `config-repo/vendor-triggers/<type>.sh` — implementing the unified `trigger-result.json` interface contract.
2. Ensure the script writes the required fields to `trigger-result.json` (at `$TARGET_DIR`):

   ```json
   {
     "shouldTrigger":   true|false,
     "dedupBuildType":  "NONE"|"NOT_ALREADY_BUILT",
     "scmRef":          "<optional SCM ref, branch, or tag; blank/empty implies HEAD>",
     "publishName":     "<optional publish name override>",
     "releaseType":     "<optional release type, e.g. NIGHTLY, WEEKLY, or RELEASE>"
   }
   ```

3. Add a `{ "type": "<type>", "versions": [...] }` entry to `trigger_config.json`
4. Add `"<type>"` to the relevant deployment's `triggers` array in `jenkins_job_config.json`
5. Re-run the seed job — the trigger job is created automatically. No changes to the pipeline repository are required.

### Example — Artifactory-backed build tag detection

```json
{
  "type": "detect-build-tag-for-artifactory",
  "versions": [
    {
      "version":         "jdk21",
      "monitorRepo":     "https://github.ibm.com/runtimes/openj9-openjdk-jdk21.git",
      "targetRepo":      "https://artifactory.example.com/openj9-binaries",
      "buildTagPattern": "jdk-21\\..+_openj9-.+",
      "publishNameMap":  "s/_openj9-/-/",
      "targetReleaseTagMap": "s/$/-release/",
      "enabled": true
    }
  ]
}
```

The vendor script `config-repo/vendor-triggers/detect-build-tag-for-artifactory.sh`
reads the same `monitorRepo`/`targetRepo`/`buildTagPattern`/`publishNameMap`/
`targetReleaseTagMap` fields and queries Artifactory instead of GitHub releases.

---

## `TriggerScriptRunner` Reference

```text
ci/jenkins/lib/TriggerScriptRunner.groovy

Resolution order:
  1. config-repo/vendor-triggers/<type>.sh
  2. scripts/triggers/<type>.sh
  3. error (all types)

Environment set for scripts:
  WORKSPACE                   — Jenkins agent workspace
  TARGET_DIR                  — <WORKSPACE>/trigger-<type>-output
  TRIGGER_VERSION_CONFIG_FILE — <WORKSPACE>/trigger-version-config.json
  PIPELINE_ROOT               — ci-adoptium-pipelines checkout root
  GITHUB_TOKEN                — injected via withCredentials when configured

Public API:
  Map run(String triggerType, Map versionConfig)
  boolean scriptExists(String triggerType)
  void setGithubTokenCredentialId(String credId)
```

---

## Deployment Folder Layout

```text
Jenkins root
└── <pipelineBaseFolder>/           (from jenkins_job_config.json)
    ├── <deployment.folder>/        e.g. "release"
    │   ├── Build_openjdk_launchers/
    │   │   └── Build_openjdk21_launch
    │   ├── Build_openjdk/          (lazy-created at launch run time)
    │   └── Triggers/
    │       └── Trigger_detect-ga-tag   (daily cron — secured to release team)
    └── <deployment.folder>/        e.g. "beta"
        ├── Build_openjdk_launchers/
        │   └── Build_openjdk21_launch
        ├── Build_openjdk/
        └── Triggers/
            ├── Trigger_detect-build-tag-for-github-release  (daily cron)
            └── Trigger_weekly-head                          (weekly cron)
```

Jenkins folder-level security is applied at the deployment folder boundary.
The seed job creates these folders — operators apply security to them after
the first seed run.

---

## Related Documentation

- [`docs/JOB_DSL_AUTOMATION.md`](./JOB_DSL_AUTOMATION.md) — seed job setup and deployment model
- [`docs/CI_AGNOSTIC_ARCHITECTURE.md`](./CI_AGNOSTIC_ARCHITECTURE.md) — three-layer pipeline architecture
- [`scripts/lib/trigger-utils.py`](../scripts/lib/trigger-utils.py) — Python utility: GitHub API query, trigger-result.json writing
- [`scripts/triggers/`](../scripts/triggers/) — default trigger scripts
- [`ci/jenkins/lib/TriggerScriptRunner.groovy`](../ci/jenkins/lib/TriggerScriptRunner.groovy) — script resolution and execution
- [`ci/jenkins/Jenkinsfile.trigger`](../ci/jenkins/Jenkinsfile.trigger) — Jenkins CI orchestration
- [`ci/jenkins/job-dsl/seed/seed_job_dsl.groovy`](../ci/jenkins/job-dsl/seed/seed_job_dsl.groovy) — trigger job generation

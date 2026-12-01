# Job DSL Automation

This document describes how Jenkins pipeline jobs are created and updated using Job DSL scripts that read configuration from a vendor-specific configuration repository.

## Overview

All Jenkins pipeline jobs are defined as code using Job DSL scripts. A seed **Pipeline** job reads these scripts and creates/updates all launch and platform build jobs automatically. This ensures jobs are reproducible and version-controlled.

**Key points**:

- The seed job is a Jenkins **Pipeline** job using "Pipeline from SCM" — it points at a `Jenkinsfile.seed` that the vendor places in their config repository.
- A template `Jenkinsfile.seed` is provided at [`ci/jenkins/Jenkinsfile.seed`](../ci/jenkins/Jenkinsfile.seed) — copy it into your config repository and adjust as needed.
- Credentials for both repositories are managed entirely by the Jenkins Credentials store — nothing is placed on agents manually.
- The seed job does **not** regenerate itself. It is a permanent, manually configured Pipeline job.

## Prerequisites

See [JENKINS_REQUIREMENTS.md](./JENKINS_REQUIREMENTS.md) for the full list of
mandatory Jenkins instance requirements (plugins, node labels, timeout behaviour).

In summary, your Jenkins instance must have:

1. **Job DSL Plugin** installed and configured
1. **Pipeline Plugin** installed
1. **Git Plugin** installed
1. **Workspace Cleanup Plugin** (`ws-cleanup`) installed
1. **Build Timeout Plugin** (`build-timeout`) installed
1. **Script Security** configured to allow Job DSL scripts
1. At least one agent labelled **`ci.role.worker`** online
1. Access to:
   - `https://github.com/adoptium/ci-adoptium-pipelines.git` (pipeline code)
   - Your vendor-specific configuration repository

## Architecture

```text
openjdk-build-seed-job  (Pipeline job — Pipeline from SCM → config repo Jenkinsfile.seed)
  │
  ├─ Pipeline SCM checkout: vendor config repo → workspace root
  │    vendor-scripts/*.params.json visible at workspace root
  │
  ├─ stage('Checkout pipeline repo')
  │    git checkout ci-adoptium-pipelines → pipelines/
  │
  └─ stage('Generate jobs')  [jobDsl step]
       pipelines/ci/jenkins/job-dsl/seed/seed_job_dsl.groovy
         reads adoptium_pipeline_config.json   (active JDK versions, repo URLs)
         reads jenkins_job_config.json         (log rotation, default params)
         reads pipelines/scripts/stages/       (default stage params)
         reads vendor-scripts/                 (vendor stage param overrides)
         creates Build_openjdk_launchers/ folder + one launch job per JDK version
         creates Build_openjdk/ folder + Jenkins views for each enabled JDK version

Build_openjdk_launchers/Build_openjdk21_launch  (Pipeline — Jenkinsfile.launch)
  stage('Initialize'):
    compares params._GENERATED_PIPELINE_SHA (baked in by seed) vs env.GIT_COMMIT
    → fails immediately with instructions if they differ (job is stale — re-run seed)
  reads configurations/jdk21_pipeline_config.json  (available platforms)
  stage('Create/Update Platform Jobs') — runs on every launch:
    jobDsl → openjdk_build_pipeline_job_dsl.groovy  (per platform)
      checks Jenkins.instance for existing job + stored pipeline-sha
      skips if job exists and pipeline-sha matches current GIT_COMMIT
      otherwise creates/updates Build_openjdk/Build_openjdk21_temurin_x86-64_linux  etc.
  triggers all selected platform builds in parallel
```

## Setup Instructions

### Step 1: Copy the Jenkinsfile.seed template into your config repository

Copy [`ci/jenkins/Jenkinsfile.seed`](../ci/jenkins/Jenkinsfile.seed)
from this repository into the **root of your vendor config repository** (or any path you prefer):

```text
<your-config-repo>/
  Jenkinsfile.seed          ← copied from this template
  adoptium_pipeline_config.json
  jenkins_job_config.json
  vendor-scripts/
    020-build.params.json
    ...
```

The default pipeline repository URL and branch are read from `repository.url` and
`repository.branch` in `adoptium_pipeline_config.json`. No changes to `Jenkinsfile.seed`
are needed for a standard production setup.

### Step 2: Create the Pipeline seed job in Jenkins

1. In Jenkins, create a new **Pipeline** job named `openjdk-build-seed-job`

1. **Add Parameters** — click *This project is parameterized* and add the following String Parameters **in the Jenkins job configuration UI**:

   | Name | Required | Default | Description |
   |---|---|---|---|
   | `CONFIG_REPO_URL` | ✅ required | *(your config repository URL)* | URL of your vendor config repository |
   | `CONFIG_REPO_BRANCH` | ✅ required | `main` | Branch of your vendor config repository |
   | `PIPELINE_BASE_FOLDER` | development only | *(leave blank)* | Override the Jenkins folder under which all jobs are placed — see [Development Fork Workflow](#development-fork-workflow) |
   | `PIPELINES_REPO_URL` | development only | *(leave blank)* | Override the `ci-adoptium-pipelines` repository URL — see [Development Fork Workflow](#development-fork-workflow) |
   | `PIPELINES_REPO_BRANCH` | development only | *(leave blank)* | Override the `ci-adoptium-pipelines` branch — see [Development Fork Workflow](#development-fork-workflow) |

   > **Important**: do not declare these in `Jenkinsfile.seed`. A `parameters {}` block in a Jenkinsfile causes Jenkins to reset values to the Jenkinsfile defaults on every run, wiping whatever the operator set.
   >
   > **Production jobs**: leave `PIPELINE_BASE_FOLDER`, `PIPELINES_REPO_URL`, and `PIPELINES_REPO_BRANCH` absent or blank. The production folder comes from `jenkins_job_config.json`; the pipeline repo comes from `adoptium_pipeline_config.json`.

1. Under **Pipeline**:
   - **Definition**: `Pipeline script from SCM`
   - **SCM**: Git
   - **Repository URL**: your vendor config repository URL
   - **Credentials**: select a Jenkins-managed credential if the repository is private
   - **Branch Specifier**: your config repository branch (e.g. `main`)
   - **Script Path**: `Jenkinsfile.seed` *(or the path you chose in Step 1)*

1. Under **Build Triggers**, enable automatic runs so the generated jobs stay in step with the vendor config repository:
   - **GitHub hook trigger for GITScm polling** — the seed job runs as soon as GitHub delivers a push event for the config repository. Requires a GitHub webhook on the config repository pointing at `https://<your-jenkins>/github-webhook/` (content type `application/json`, *push* events).
   - **Poll SCM** — Jenkins polls the config repository on a schedule (e.g. `H/15 * * * *`). Use this as a fallback if webhooks cannot reach Jenkins, or alongside the hook as a safety net for missed deliveries.

   > **Parameters**: triggered runs use the *default* values of the job parameters. Set the defaults of `CONFIG_REPO_URL` and `CONFIG_REPO_BRANCH` (Step 2, *Add Parameters*) to your production values, otherwise triggered runs fail with "CONFIG_REPO_URL is required".
   >
   > **Scope**: the triggers watch the repository and branch configured under **Pipeline → SCM**, i.e. the vendor config repository. Changes to `ci-adoptium-pipelines` are not watched; see [Maintenance](#re-running-the-seed-job).
   >
   > **Development seed jobs**: do not enable these triggers on the development seed job — run it manually.

1. Save the job.

> **Note**: The Pipeline SCM step checks out the vendor config repository to the workspace
> root, so `adoptium_pipeline_config.json`, `jenkins_job_config.json`,
> `configurations/`, and `vendor-scripts/` are all immediately available to the Job
> DSL script without any additional checkout steps. Credentials are handled natively
> by the Git plugin using the Jenkins Credentials store.
>
> **Multiple deployments**: the folder layout and security boundaries are defined
> in `jenkins_job_config.json` via `pipelineBaseFolder` and `deployments[]`. A
> single seed run generates all deployments. See [Deployments](#deployments) below.

### Step 3: Run the seed job

1. Click **Build with Parameters**
1. Set `CONFIG_REPO_URL` to your config repository URL (e.g. `https://github.com/adoptium/ci-temurin-config.git`)
1. Set `CONFIG_REPO_BRANCH` to your branch (e.g. `main`)
1. Click **Build**

The job will:

- Check out `ci-adoptium-pipelines` into `pipelines/`
- Collate stage parameters from `pipelines/scripts/stages/` and `vendor-scripts/`
- Read `adoptium_pipeline_config.json` and `jenkins_job_config.json` from the config repository
- Read `trigger_config.json` if present
- Create one set of folders per deployment under `pipelineBaseFolder`
- Create one launch job per enabled JDK version under `Build_openjdk_launchers/`
- Create a Jenkins view for each enabled JDK version

### Step 4: Create Platform Build Jobs

Simply run a launch job (e.g. `Build_openjdk_launchers/Build_openjdk21_launch`).
Platform jobs are created automatically — no extra flag is needed.

> **Launch jobs keep the platform build jobs up to date.** On every run, before any
> build is triggered, the launch job's `Create/Update Platform Jobs` stage creates
> each selected platform build job (`Build_openjdk/...`) if it does not already exist.
> It also regenerates the job if the `ci-adoptium-pipelines` repository has been
> updated since the job was last generated. It detects this by comparing the
> `pipeline-sha:<sha>` recorded in the build job's description with the SHA of the
> `ci-adoptium-pipelines` commit the launch job checked out. If the SHAs match, the
> job is left untouched. You therefore never need to create or update platform build
> jobs by hand. The launch jobs themselves are only regenerated by the seed job (see
> check 1 below).
>
> The description of a generated platform build job looks like this, with the SHA on
> the last line being the one compared:
>
> ```text
> Platform-specific build pipeline for OpenJDK 11 (temurin) on x64/linux.
> pipeline-sha:9f245bb070263a8df69d82a1bf75653de0e4784b
> ```

Each launch run performs two SHA-based staleness checks:

**1. Launch job self-check (Initialize stage)**
The seed job stamps its `ci-adoptium-pipelines` checkout SHA into each launch
job's description as `pipeline-sha:<sha>`. At the start of every run the launch
job reads that value via `currentBuild.rawBuild.parent.getDescription()` and
compares it against `env.GIT_COMMIT` — the SHA Jenkins actually checked out to
execute `Jenkinsfile.launch`. If they differ the build fails immediately with a
clear message:

```text
This launch job is out of date.
  Job generated from : <old-sha>
  Current SCM SHA    : <new-sha>

The ci-adoptium-pipelines commit has changed since this job was last generated.
Re-run the seed job (openjdk-build-seed-job) to regenerate it, then retry this build.
```

**2. Platform job check (Create/Update Platform Jobs stage)**
On every launch run the `'Create/Update Platform Jobs'` stage compares the
`pipeline-sha` stored in each platform job's description against the SHA of the
`ci-adoptium-pipelines` commit that the launch job checked out (`GIT_COMMIT`).
If they differ, or the job does not yet exist, the job is regenerated. If they
match the job is left untouched and the stage moves on immediately.

Platform jobs created this way will look like:

- `Build_openjdk/Build_openjdk21_temurin_x86-64_linux`
- `Build_openjdk/Build_openjdk21_temurin_aarch64_mac`

## Configuration

### Active JDK Versions

Active versions are defined in `adoptium_pipeline_config.json` in the config repository:

```json
{
  "activeJdkVersions": [
    { "version": "jdk21", "enabled": true },
    { "version": "jdk17", "enabled": true },
    { "version": "jdk11", "enabled": false }
  ],
  "configFilePrefix": "configurations/",
  "configFileSuffix": "_pipeline_config.json"
}
```

The seed reads enabled entries and creates one launch job per version.

### Stage Parameters

Stage parameters are collated at seed-job time from two sources:

1. **Default params** — `pipelines/scripts/stages/*.params.json` (from `ci-adoptium-pipelines`)
1. **Vendor overrides** — `vendor-scripts/*.params.json` (from the vendor config repository, checked out to workspace root by the Pipeline SCM step)

Vendor files can add new parameters, replace defaults, or suppress defaults via `ignoreDefaultParams`.
The collated set is baked into every launch job and platform build job, with a hidden
`STAGE_PARAM_NAMES` meta-parameter that `Jenkinsfile.launch` uses to forward all stage
params to platform builds automatically.

### Job Parameters

Default parameter values are declared per-deployment inside `jenkins_job_config.json`.
Each deployment carries its own complete `jobConfiguration` — there is no shared base
with per-deployment overrides; every deployment is fully self-contained.

```json
{
  "pipelineBaseFolder": "temurin",
  "deployments": [
    {
      "name": "release",
      "folder": "release",
      "jobConfiguration": {
        "defaultParameters": {
          "RUN_TESTS": true,
          "ENABLE_INSTALLERS": true,
          "SIGN_ARTIFACTS": true,
          "PUBLISH_ARTIFACTS": true,
          "RUN_REPRODUCIBLE_COMPARE": false,
          "CLEAN_WORKSPACE_AFTER_STAGE": true,
          "RELEASE_TYPE": "RELEASE"
        },
        "logRotation": {
          "daysToKeep": 30,
          "numToKeep": 50,
          "artifactDaysToKeep": 7,
          "artifactNumToKeep": 10
        }
      }
    }
  ]
}
```

## Deployments

Deployments define independent Jenkins folder namespaces for the pipeline — each
with its own set of launch jobs, build jobs, trigger jobs, and security boundary.

Declare deployments in `jenkins_job_config.json`:

```json
{
  "pipelineBaseFolder": "temurin",
  "deployments": [
    {
      "name": "release",
      "folder": "release",
      "description": "Production release pipeline — restricted access",
      "jobConfiguration": {
        "defaultParameters": {
          "RELEASE_TYPE": "RELEASE",
          "PUBLISH_ARTIFACTS": true,
          "SIGN_ARTIFACTS": true,
          "RUN_TESTS": true,
          "CLEAN_WORKSPACE_AFTER_STAGE": true
        },
        "logRotation": {
          "daysToKeep": 30,
          "numToKeep": 50,
          "artifactDaysToKeep": 7,
          "artifactNumToKeep": 10
        }
      },
      "triggers": [
        { "type": "detect-ga-tag", "cronSchedule": "H * 15-31 * *" }
      ]
    },
    {
      "name": "beta",
      "folder": "beta",
      "description": "EA/beta and weekly HEAD builds",
      "jobConfiguration": {
        "defaultParameters": {
          "RELEASE_TYPE": "WEEKLY",
          "PUBLISH_ARTIFACTS": true,
          "SIGN_ARTIFACTS": true,
          "RUN_TESTS": true,
          "RUN_REPRODUCIBLE_COMPARE": true,
          "CLEAN_WORKSPACE_AFTER_STAGE": true
        },
        "logRotation": {
          "daysToKeep": 14,
          "numToKeep": 30,
          "artifactDaysToKeep": 7,
          "artifactNumToKeep": 5
        }
      },
      "triggers": [
        { "type": "detect-build-tag-for-github-release", "cronSchedule": "H 20 * * *" },
        { "type": "weekly-head", "cronSchedule": "H 7 * * 6" }
      ]
    }
  ]
}
```

The effective folder for each deployment is `pipelineBaseFolder/deployment.folder`:

```text
Jenkins root
└── temurin/
    ├── release/
    │   ├── Build_openjdk_launchers/   — launch jobs
    │   ├── Build_openjdk/             — platform build jobs (lazy-created)
    │   └── Triggers/
    │       └── Trigger_detect-ga-tag  — daily cron (secure to release team)
    └── beta/
        ├── Build_openjdk_launchers/
        ├── Build_openjdk/
        └── Triggers/
            ├── Trigger_detect-build-tag-for-github-release  — daily cron
            └── Trigger_weekly-head                          — weekly cron
```

Each deployment owns its full `jobConfiguration` — default parameters and log
rotation are set independently per deployment, so `release` and `beta` can have
different retention policies, publish flags, and release types without any merging.

Apply Jenkins folder-level security to `temurin/release/` after the first seed
run to restrict access to the release deployment.

For automated trigger configuration, see [`docs/TRIGGER_ARCHITECTURE.md`](./TRIGGER_ARCHITECTURE.md).

## Maintenance

### Re-running the Seed Job

Run the seed job any time to pick up changes to:

- Active JDK versions (`adoptium_pipeline_config.json`)
- Default parameters or log rotation (`jenkins_job_config.json`)
- Stage parameter definitions (`scripts/stages/*.params.json` or `vendor-scripts/*.params.json`)
- Job DSL script changes (`ci/jenkins/job-dsl/`)

The config repository is re-checked out by the Pipeline SCM step; `pipelines/` (ci-adoptium-pipelines) is re-checked out by the explicit `git` step in `Jenkinsfile.seed`.

If the seed job has **GitHub hook trigger for GITScm polling** and/or **Poll SCM** enabled (see [Step 2](#step-2-create-the-pipeline-seed-job-in-jenkins)), it re-runs automatically on every push to the config repository branch, so config-only changes need no manual run. Changes in `ci-adoptium-pipelines` (e.g. Job DSL scripts or `*.params.json`) do not trigger it; run the seed job manually after those.

### Adding/Removing JDK Versions

1. Edit `adoptium_pipeline_config.json` in the config repository — set `"enabled": false` or add a new entry
1. Commit and push
1. Re-run the seed job

### Updating Platform Jobs

1. Edit `jenkins_job_config.json` in the config repository or the Job DSL scripts
1. Commit and push
1. Re-run the seed job

Platform build jobs are automatically regenerated on the next launch run — the
launch job detects that the `pipeline-sha` stored in each job's description no
longer matches the current `ci-adoptium-pipelines` checkout and recreates it.
No manual flag is required.

> **Note**: if `ci-adoptium-pipelines` has changed the launch job itself will
> fail in the `Initialize` stage before reaching `'Create/Update Platform Jobs'`.
> Re-run the seed job first, then re-run the launch job.

### Updating Pipeline Code

Changes to `Jenkinsfile` files or stage scripts in `ci-adoptium-pipelines` take effect on the next platform build run — no seed job run needed.

### Pinning to a specific pipeline repository version

Set `repository.url` and `repository.branch` in `adoptium_pipeline_config.json` in your config repository:

```json
{
  "repository": {
    "url": "https://github.com/adoptium/ci-adoptium-pipelines.git",
    "branch": "v2.1.0"
  }
}
```

Commit and push to your config repository, then re-run the seed job. The new URL and branch are baked into all generated launch and platform build jobs automatically.

---

## Development Fork Workflow

When developing changes to `ci-adoptium-pipelines` itself you need to test against
your own fork without touching the production Jenkins jobs. The seed job supports
three optional override parameters that together let you do this entirely through
the Jenkins UI — no config file edits or revert commits required.

### How it works

The three parameters form a chain that propagates your fork URL/branch all the way
down to every generated job:

```text
Seed job parameters
  PIPELINES_REPO_URL    → checkout your fork into pipelines/
  PIPELINES_REPO_BRANCH → baked into every generated launch job SCM definition
  PIPELINE_BASE_FOLDER  → all generated jobs land in a sandbox folder

Launch job (generated)
  PIPELINES_REPO_URL/BRANCH baked as job params
    → forwarded to openjdk_build_pipeline_job_dsl.groovy
      → baked into every generated platform build job SCM definition
```

### Setup: create a development seed job

Create a **second** seed job (e.g. `openjdk-build-seed-job-dev`) pointing at the
same `Jenkinsfile.seed`. In the Jenkins job configuration UI add **all five**
String Parameters:

| Parameter | Example value | Purpose |
|---|---|---|
| `CONFIG_REPO_URL` | `https://github.com/my-org/temurin-config.git` | Your config repository (can be same as production) |
| `CONFIG_REPO_BRANCH` | `my-feature-branch` | Your config repository branch |
| `PIPELINE_BASE_FOLDER` | `my-sandbox/dev` | Sandbox folder — **must differ from the production folder** |
| `PIPELINES_REPO_URL` | `https://github.com/my-org/ci-adoptium-pipelines.git` | Your pipeline repository fork |
| `PIPELINES_REPO_BRANCH` | `my-feature-branch` | Your pipeline fork branch |

> **Safety guard**: `PIPELINE_BASE_FOLDER` is validated at runtime. If it is
> blank, or matches the production folder defined in `jenkins_job_config.json`,
> the seed job fails immediately. This prevents accidentally overwriting production
> jobs with a fork build.

### Running the development seed

1. Click **Build with Parameters** on `openjdk-build-seed-job-dev`
1. Fill in all five parameters
1. Click **Build**

The seed job will:

- Check out your config repository fork/branch
- Check out your pipeline repository fork/branch into `pipelines/`
- Generate all launch and platform build jobs under `PIPELINE_BASE_FOLDER`
- Bake `PIPELINES_REPO_URL` and `PIPELINES_REPO_BRANCH` into each generated
  launch job as parameters **and** as its Pipeline SCM definition

### What gets baked in

After the seed run:

- Each **launch job**'s Pipeline SCM definition points at your fork/branch, so
  `Jenkinsfile.launch` is fetched from your fork on every run
- Each **launch job** carries `PIPELINES_REPO_URL` and `PIPELINES_REPO_BRANCH`
  as visible job parameters — these are forwarded to the `openjdk_build_pipeline_job_dsl`
  step when platform build jobs are created/updated
- Each **platform build job**'s Pipeline SCM definition points at your fork/branch,
  so `Jenkinsfile.declarative` is fetched from your fork on every run

The production jobs under the production folder are completely untouched.

## Troubleshooting

### Seed Job Fails with "CONFIG_REPO_URL is required"

**Cause**: Seed job run without parameters.

**Fix**: Use **Build with Parameters** and supply `CONFIG_REPO_URL` and `CONFIG_REPO_BRANCH`.

### Config Repository Checkout Fails with Authentication Error

**Cause**: The vendor config repository is private but no credential is configured.

**Fix**: Set `configRepoCredentialsId` in `jenkins_credential_config.json` in your config repository and re-run the seed job. The credential ID is baked into every generated launch and platform build job automatically.

### Seed Job Fails with "vendor-scripts/ not found"

**Cause**: The `vendor-scripts/` directory does not exist in the workspace root.

**Fix**: Verify that your config repository contains a `vendor-scripts/` directory. The Pipeline SCM step checks out the config repository to the workspace root — if `vendor-scripts/` is missing from the repository, create it and add at least a placeholder `*.params.json` file (can be one with empty `parameterGroups`).

### Seed Job Fails with "adoptium_pipeline_config.json / jenkins_job_config.json not found"

**Cause**: One of the required JSON files is missing from the vendor config repository root.

**Fix**: Verify that both `adoptium_pipeline_config.json` and `jenkins_job_config.json` exist at the root of the config repository.

### Seed Job Fails with "Script Security"

**Cause**: Jenkins Script Security is blocking Job DSL operations.

**Fix**: Go to **Manage Jenkins → In-process Script Approval** and approve the required signatures.

### Launch Job Doesn't Show All Platforms

**Cause**: The `PLATFORMS` choice parameter is populated at seed-job time. Platforms added to the config after the last seed run will not appear.

**Fix**: Re-run the seed job.

### Launch Job Fails in Initialize — "This launch job is out of date"

**Cause**: The `ci-adoptium-pipelines` SCM branch has moved to a new commit
since the seed job last generated this launch job. The `pipeline-sha` stamped
in the job's description no longer matches `GIT_COMMIT`.

**Fix**: Re-run the seed job (`openjdk-build-seed-job`). It will regenerate the
launch job with the new SHA. Then retry the launch build.

### Launch Job Fails in Initialize — script approval required

**Cause**: `currentBuild.rawBuild.parent.getDescription()` is blocked by the
Jenkins Script Security sandbox on first use.

**Fix**: Go to **Manage Jenkins → In-process Script Approval** and approve:

```text
method hudson.model.AbstractItem getDescription
```

This is a one-time, read-only approval scoped to the current job's own metadata.

### Platform Jobs Not Created / Out of Date

**Cause**: The platform job does not yet exist, or it was generated from a
different `ci-adoptium-pipelines` commit than the one the launch job has
checked out.

**Fix**: Simply run (or re-run) the launch job. The `'Create/Update Platform
Jobs'` stage automatically detects the mismatch via the `pipeline-sha` tag
embedded in each job's description and regenerates any job that is missing or
out of date.

## Related Documentation

- [`ci/jenkins/Jenkinsfile.seed`](../ci/jenkins/Jenkinsfile.seed) — template seed Jenkinsfile to copy into your config repository
- [BUILD_JOB_NAMING_CONVENTION.md](./BUILD_JOB_NAMING_CONVENTION.md) — Job naming schema and folder layout
- [BUILD_UID Integration](BUILD_UID_INTEGRATION.md) — Pipeline restart safety
- [ci/jenkins/README.md](../ci/jenkins/README.md) — Jenkins integration overview
- [CODE_CONFIG_SEPARATION.md](./CODE_CONFIG_SEPARATION.md) — Config repository JSON reference

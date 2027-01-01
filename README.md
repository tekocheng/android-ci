# android-ci

Shared reusable GitHub Actions workflows for Android apps (`hearth`, `nagi`, `hone`, `bootkit`, `buku-kas`, `mushafku`).

This repo stores **no secrets and no release artifacts**. Each app keeps its own signing secrets, tags, GitHub Releases, changelogs, in-app updater URLs, Obtainium URLs, and Telegram/web hub feeds.

## Workflows

- `.github/workflows/android-release.yml` — validates inputs, computes monotonic `versionCode` and `versionName`, verifies the release keystore via `keytool`, builds/tests/lints with least-privilege permissions (`build` has `contents: read`; `publish` has `contents: write`), stages APK + SHA-256 checksums, publishes the GitHub Release, and prunes strictly older CI/canary prereleases.
- `.github/workflows/android-verify.yml` — runs `testDebugUnitTest` (and optional `lintDebug`) for `push` / `pull_request` checks.

## Caller Mapping

| Repo | `gradle_version` | `signing_env_prefix` | `version_pass_mode` | `version_code_offset` | `checksum_mode` | `apk_name_pattern` | Extra |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `hearth` | `9.7.1` | `HEARTH_` | `env` | `3` | `per_apk` | `hearth-v{version}-release.apk` | `run_lint: true` |
| `nagi` | `9.7.1` | `NAGI_` | `env` | `0` | `per_apk` | `nagi-v{version}-release.apk` | `run_lint: true` |
| `hone` | `9.7.1` | `HONE_` | `env` | `0` | `per_apk` | `hone-v{version}-release.apk` | `run_lint: true` |
| `bootkit` | `9.7.1` | `BOOTKIT_` | `gradle_prop` | `0` | `sums` | `Bootkit-v{version}.apk` | `include_version_code_marker: true` |
| `buku-kas` | `9.7.1` | `""` | `env` | `0` | `sums` | `BukuKas-v{version}.apk` | `run_lint: false`, `upload_room_schemas: true` |
| `mushafku` | `9.9.4` | `""` | `env` | `0` | `sums` | `Mushafku-v{version}.apk` | `run_lint: true`, `upload_lint_report: true` |

## Minimal Caller Example

```yaml
name: Build Nagi APK

on:
  push:
    tags: ["v*"]
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: release-${{ github.ref }}
  cancel-in-progress: false

jobs:
  release:
    uses: tekocheng/android-ci/.github/workflows/android-release.yml@v1
    with:
      app_name: Nagi
      artifact_prefix: nagi
      apk_name_pattern: "nagi-v{version}-release.apk"
      gradle_version: "9.7.1"
      signing_env_prefix: "NAGI_"
      version_pass_mode: env
      checksum_mode: per_apk
      run_lint: true
    secrets:
      KEYSTORE_BASE64: ${{ secrets.NAGI_KEYSTORE_BASE64 }}
      KEYSTORE_PASSWORD: ${{ secrets.NAGI_KEYSTORE_PASSWORD }}
      KEY_ALIAS: ${{ secrets.NAGI_KEY_ALIAS }}
      KEY_PASSWORD: ${{ secrets.NAGI_KEY_PASSWORD }}
```

## Validation

Run `python3 tests/test_workflows.py` to check YAML hygiene, `bash -n` syntax on every embedded `run:` block, version resolution, and CI tag pruning comparisons.

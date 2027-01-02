#!/usr/bin/env python3
"""Validate reusable workflow YAML hygiene, shell syntax, version math, and CI pruning."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile

BASH = shutil.which("bash") or "/bin/bash"

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def extract_run_blocks(text: str) -> list[tuple[str, str]]:
    lines = text.splitlines()
    blocks: list[tuple[str, str]] = []
    cur_step = "unknown"
    i = 0
    while i < len(lines):
        line = lines[i]
        m_name = re.match(r"^\s*-\s+name:\s*(.+?)\s*$", line)
        if m_name:
            cur_step = m_name.group(1)
        m_run = re.match(r"^(\s*)run:\s*\|\s*$", line)
        if m_run:
            base_indent = len(m_run.group(1))
            i += 1
            body: list[str] = []
            body_indent: int | None = None
            while i < len(lines):
                raw = lines[i]
                if raw.strip() == "":
                    body.append("")
                    i += 1
                    continue
                indent = len(raw) - len(raw.lstrip(" "))
                if indent <= base_indent:
                    break
                if body_indent is None:
                    body_indent = indent
                body.append(raw[body_indent:])
                i += 1
            blocks.append((cur_step, "\n".join(body).rstrip() + "\n"))
            continue
        i += 1
    return blocks


def main() -> None:
    assert WORKFLOWS, "No workflow YAML files found."
    release_blocks: dict[str, str] = {}

    for wf in WORKFLOWS:
        text = wf.read_text(encoding="utf-8")
        assert "\t" not in text, f"Tab character found in {wf}"
        assert "workflow_call:" in text, f"Missing workflow_call in {wf}"
        blocks = extract_run_blocks(text)
        assert blocks, f"No multiline run blocks found in {wf}"
        for step, script in blocks:
            proc = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
            assert proc.returncode == 0, f"bash -n failed in {wf.name} / {step}:\n{proc.stderr}"
            if wf.name == "android-release.yml":
                release_blocks[step] = script
        print(f"OK syntax: {wf.name} ({len(blocks)} run blocks)")

    # Verify version resolution across branch CI, exact stable tag commit, offset, and override.
    resolve_script = release_blocks["Resolve version"]
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "app"
        (repo / "app").mkdir(parents=True)
        out_file = Path(td) / "gh_out"
        git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (repo / "app" / "build.gradle.kts").write_text('val baseVersion = "1.0.2"\n', encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "c1")
        git("tag", "v1.0.1")

        def run_resolve(extra_env: dict[str, str], expect_ok: bool = True) -> dict[str, str]:
            out_file.write_text("", encoding="utf-8")
            env = {
                "PATH": subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True),
                "GITHUB_OUTPUT": str(out_file),
                "GITHUB_REF_TYPE": "branch",
                "GITHUB_REF_NAME": "main",
                "INPUT_VER": "",
                "INPUT_PUBLISH": "true",
                "BUILD_MODE": "release-signed",
                "VERSION_CODE_OFFSET": "0",
                **extra_env,
            }
            proc = subprocess.run(["bash", "-c", resolve_script], cwd=repo, env=env, capture_output=True, text=True)
            if expect_ok:
                assert proc.returncode == 0, f"Resolve failed:\n{proc.stdout}\n{proc.stderr}"
                return dict(line.split("=", 1) for line in out_file.read_text(encoding="utf-8").splitlines() if "=" in line)
            assert proc.returncode != 0, f"Expected failure for env={extra_env}"
            return {}

        exact = run_resolve({})
        assert exact["version_name"] == "1.0.2" and exact["should_publish"] == "false", exact

        (repo / "f.txt").write_text("x\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "c2")
        git("tag", "v1.0.2-ci.1.deadbee")
        (repo / "f.txt").write_text("y\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "c3")

        ci = run_resolve({"VERSION_CODE_OFFSET": "3"})
        assert ci["version_name"].startswith("1.0.2-ci.2."), ci
        assert ci["version_code"] == "6", ci
        assert ci["is_prerelease"] == "true" and ci["should_publish"] == "true", ci

        no_pub = run_resolve({"BUILD_MODE": "debug"})
        assert no_pub["should_publish"] == "false", no_pub

        ovr = run_resolve({"INPUT_VER": "v2.0.0"})
        assert ovr["version_name"] == "2.0.0" and ovr["is_prerelease"] == "false" and ovr["should_publish"] == "true", ovr

        ovr_ci = run_resolve({"INPUT_VER": "0.8.4-ci.5.abc1234"})
        assert ovr_ci["version_name"] == "0.8.4-ci.5.abc1234" and ovr_ci["is_prerelease"] == "true", ovr_ci

        tag = run_resolve({"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v1.0.2"})
        assert tag["release_tag"] == "v1.0.2" and tag["is_prerelease"] == "false" and tag["should_publish"] == "true", tag

        run_resolve({"INPUT_VER": "1.0.2;rm -rf /"}, expect_ok=False)
        run_resolve({"INPUT_VER": "0.8.4-c1.5"}, expect_ok=False)
        run_resolve({"INPUT_VER": "0.8.4-rc.1"}, expect_ok=False)
        print("OK resolve version cases")

    # Verify resolve version when a repo has no stable tags yet (hearth/mushafku case).
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "no_stable"
        (repo / "app").mkdir(parents=True)
        out_file = Path(td) / "gh_out"
        git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (repo / "app" / "build.gradle.kts").write_text('val baseVersion = "0.8.4"\n', encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "c1")
        git("tag", "v0.8.4-ci.1.aaaaaaa")
        (repo / "f.txt").write_text("2\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "c2")
        env = {
            "PATH": subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True),
            "GITHUB_OUTPUT": str(out_file),
            "GITHUB_REF_TYPE": "branch",
            "GITHUB_REF_NAME": "main",
            "INPUT_VER": "",
            "INPUT_PUBLISH": "true",
            "BUILD_MODE": "release-signed",
            "VERSION_CODE_OFFSET": "0",
        }
        proc = subprocess.run(["bash", "-c", resolve_script], cwd=repo, env=env, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        res = dict(line.split("=", 1) for line in out_file.read_text(encoding="utf-8").splitlines() if "=" in line)
        assert res["version_name"].startswith("0.8.4-ci.2.") and res["version_code"] == "2", res
        print("OK resolve version without stable tags")

    # Verify input validation rejects unsafe patterns and removed modes.
    validate_script = release_blocks["Validate workflow inputs"]
    base_val_env = {
        "PATH": subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True),
        "ARTIFACT_PREFIX": "nagi",
        "APK_NAME_PATTERN": "nagi-v{version}-release.apk",
        "SIGNING_PREFIX": "NAGI_",
        "VERSION_PASS_MODE": "env",
        "BUILD_MODE": "release-signed",
        "CHECKSUM_MODE": "per_apk",
        "VERSION_CODE_OFFSET": "0",
    }
    assert subprocess.run(["bash", "-c", validate_script], env=base_val_env, capture_output=True).returncode == 0
    assert subprocess.run(["bash", "-c", validate_script], env={**base_val_env, "APK_NAME_PATTERN": "a..b-{version}.apk"}, capture_output=True).returncode != 0
    assert subprocess.run(["bash", "-c", validate_script], env={**base_val_env, "SIGNING_PREFIX": "BAD;CMD_"}, capture_output=True).returncode != 0
    assert subprocess.run(["bash", "-c", validate_script], env={**base_val_env, "CHECKSUM_MODE": "both"}, capture_output=True).returncode != 0
    # Ensure every needs.build.outputs.<key> reference is declared under jobs.build.outputs.
    rel_text = (ROOT / ".github" / "workflows" / "android-release.yml").read_text(encoding="utf-8")
    out_block = re.search(r"    outputs:\n((?:      .+\n)+)", rel_text)
    assert out_block, "Missing jobs.build.outputs block"
    declared = set(re.findall(r"^      ([a-z_]+):", out_block.group(1), flags=re.MULTILINE))
    used = set(re.findall(r"needs\.build\.outputs\.([a-z_]+)", rel_text))
    assert used <= declared, f"Undeclared outputs referenced: {used - declared}"
    assert "pkg_artifact" not in rel_text, "pkg_artifact output should be replaced by constant release-pkg"
    assert "outputs.apk_name" not in rel_text, "apk_name output should be discovered from release-pkg to avoid secret-masking"
    assert rel_text.count("name: release-pkg") == 2, "release-pkg must be used by both upload and download steps"
    print("OK input validation and output wiring cases")

    # Verify subshell Gradle invocation passes expected args and prefixed signing env vars.
    build_script = release_blocks["Test, lint, and build APK"]
    with tempfile.TemporaryDirectory() as td:
        bin_dir = Path(td) / "bin"
        bin_dir.mkdir()
        log_file = Path(td) / "gradle.log"
        gradle_stub = bin_dir / "gradle"
        gradle_stub.write_text(
            f"#!{BASH}\n"
            f'printf "ARGS=%s\\n" "$*" > "{log_file}"\n'
            f'printf "ENV_VN=%s ENV_VC=%s KS=%s\\n" "${{APP_VERSION_NAME:-}}" "${{APP_VERSION_CODE:-}}" "${{NAGI_KEYSTORE_FILE:-}}" >> "{log_file}"\n',
            encoding="utf-8",
        )
        gradle_stub.chmod(0o755)
        sys_path = subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True)
        base_build_env = {
            "PATH": f"{bin_dir}:{sys_path}",
            "BUILD_MODE": "release-signed",
            "VERSION_PASS_MODE": "env",
            "RUN_LINT": "true",
            "SIGNING_PREFIX": "NAGI_",
            "VER_NAME": "1.0.2-ci.1.abc1234",
            "VER_CODE": "5",
            "KEYSTORE_FILE": "/tmp/ks.jks",
            "KEYSTORE_PASSWORD": "pw",
            "KEY_ALIAS": "alias",
            "KEY_PASSWORD": "kpw",
        }
        p = subprocess.run(["bash", "-c", build_script], env=base_build_env, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        out = log_file.read_text(encoding="utf-8")
        assert "ENV_VN=1.0.2-ci.1.abc1234 ENV_VC=5 KS=/tmp/ks.jks" in out, out
        assert "lintDebug assembleRelease" in out, out

        p2 = subprocess.run(
            ["bash", "-c", build_script],
            env={**base_build_env, "BUILD_MODE": "minified-preview", "VERSION_PASS_MODE": "gradle_prop", "RUN_LINT": "false"},
            capture_output=True,
            text=True,
        )
        assert p2.returncode == 0, p2.stderr
        out2 = log_file.read_text(encoding="utf-8")
        assert "-PversionName=1.0.2-ci.1.abc1234 -PversionCode=5 -PallowDebugSigning=true" in out2, out2
        assert "ENV_VN= ENV_VC= KS=" in out2, out2
        print("OK gradle subshell env/arg cases")

    # Verify Stage APK and checksums requires exactly 1 APK and generates matching checksums.
    stage_script = release_blocks["Stage APK and checksums"]
    with tempfile.TemporaryDirectory() as td:
        tmp_root = Path(td) / "runner"
        rel_dir = Path(td) / "app/build/outputs/apk/release"
        rel_dir.mkdir(parents=True)
        sys_path = subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True)
        st_env = {
            "PATH": sys_path,
            "RUNNER_TEMP": str(tmp_root),
            "BUILD_MODE": "release-signed",
            "ARTIFACT_PREFIX": "nagi",
            "APK_NAME_PATTERN": "nagi-v{version}-release.apk",
            "CHECKSUM_MODE": "per_apk",
            "VERSION_NAME": "1.0.2",
        }
        assert subprocess.run(["bash", "-c", stage_script], cwd=td, env=st_env, capture_output=True).returncode != 0
        (rel_dir / "a.apk").write_bytes(b"apk1")
        assert subprocess.run(["bash", "-c", stage_script], cwd=td, env=st_env, capture_output=True).returncode == 0
        assert (tmp_root / "release-assets/nagi-v1.0.2-release.apk.sha256").is_file()
        assert subprocess.run(["bash", "-c", stage_script], cwd=td, env={**st_env, "CHECKSUM_MODE": "sums"}, capture_output=True).returncode == 0
        assert (tmp_root / "release-assets/SHA256SUMS.txt").is_file()
        (rel_dir / "b.apk").write_bytes(b"apk2")
        assert subprocess.run(["bash", "-c", stage_script], cwd=td, env=st_env, capture_output=True).returncode != 0
        print("OK stage single-APK guard cases")

    # Verify Stage APK generates RELEASE_NOTES.md from git commits since previous stable tag.
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "repo"
        tmp_root = Path(td) / "runner"
        rel_dir = repo / "app/build/outputs/apk/release"
        rel_dir.mkdir(parents=True)
        git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (repo / "a.txt").write_text("1\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "feat: initial release")
        git("tag", "v1.0.1")
        (repo / "a.txt").write_text("2\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "chore(version): bump baseVersion to 1.0.2 [skip ci]")
        (repo / "a.txt").write_text("3\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "feat(notify): add auto FCM topics [skip ci]")
        git("tag", "v1.0.2")
        (rel_dir / "app-release.apk").write_bytes(b"apk")
        sys_path = subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True)
        rn_env = {
            "PATH": sys_path,
            "RUNNER_TEMP": str(tmp_root),
            "BUILD_MODE": "release-signed",
            "ARTIFACT_PREFIX": "bootkit",
            "APK_NAME_PATTERN": "Bootkit-v{version}.apk",
            "CHECKSUM_MODE": "sums",
            "APP_NAME": "Bootkit",
            "RELEASE_TAG": "v1.0.2",
            "VERSION_NAME": "1.0.2",
            "VERSION_CODE": "28",
            "IS_PRERELEASE": "false",
            "INCLUDE_VC_MARKER": "true",
        }
        p_rn = subprocess.run(["bash", "-c", stage_script], cwd=repo, env=rn_env, capture_output=True, text=True)
        assert p_rn.returncode == 0, p_rn.stderr
        notes = (tmp_root / "release-assets/RELEASE_NOTES.md").read_text(encoding="utf-8")
        assert "<!-- version-code:28 -->" in notes, notes
        assert "## Changes since v1.0.1" in notes, notes
        assert "feat(notify): add auto FCM topics" in notes, notes
        assert "[skip ci]" not in notes, notes
        assert "bump baseVersion" not in notes, notes
        print("OK release notes generation cases")

    # Verify publish guards against empty outputs, bad APK count, and non-404 gh errors.
    pub_script = release_blocks["Publish GitHub Release and prune older CI prereleases"]
    with tempfile.TemporaryDirectory() as td:
        bin_dir = Path(td) / "bin"
        bin_dir.mkdir()
        pkg_dir = Path(td) / "pkg"
        pkg_dir.mkdir()
        gh_stub = bin_dir / "gh"
        gh_stub.write_text(
            f"#!{BASH}\n"
            'echo "HTTP 502: Bad Gateway" >&2\n'
            "exit 1\n",
            encoding="utf-8",
        )
        gh_stub.chmod(0o755)
        sys_path = subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True)
        pub_env = {
            "PATH": f"{bin_dir}:{sys_path}",
            "GH_TOKEN": "tok",
            "GITHUB_REPOSITORY": "tekocheng/nagi",
            "GITHUB_SHA": "abc1234",
            "APP_NAME": "Nagi",
            "RELEASE_TAG": "v1.0.2-ci.1.abc1234",
            "VERSION_NAME": "1.0.2-ci.1.abc1234",
            "VERSION_CODE": "5",
            "IS_PRERELEASE": "true",
            "CHECKSUM_MODE": "per_apk",
            "INCLUDE_VC_MARKER": "false",
            "PKG_DIR": str(pkg_dir),
        }
        assert subprocess.run(["bash", "-c", pub_script], env={**pub_env, "RELEASE_TAG": ""}, capture_output=True).returncode != 0
        assert subprocess.run(["bash", "-c", pub_script], env=pub_env, capture_output=True).returncode != 0
        apk = pkg_dir / "nagi-v1.0.2-ci.1.abc1234-release.apk"
        apk.write_bytes(b"apk")
        sha = subprocess.check_output(["sha256sum", apk.name], cwd=pkg_dir, text=True)
        (pkg_dir / f"{apk.name}.sha256").write_text(sha, encoding="utf-8")
        p_502 = subprocess.run(["bash", "-c", pub_script], env=pub_env, capture_output=True, text=True)
        assert p_502.returncode != 0 and "Failed to query release" in p_502.stdout, p_502.stdout + p_502.stderr
        (pkg_dir / "extra.apk").write_bytes(b"apk2")
        p_two = subprocess.run(["bash", "-c", pub_script], env=pub_env, capture_output=True, text=True)
        assert p_two.returncode != 0 and "Expected exactly 1 APK" in p_two.stdout, p_two.stdout + p_two.stderr
        print("OK publish guard cases")

    # Extract and test is_older_ci_tag directly from the publish script.
    m_fn = re.search(r"(ci_tag_re=.*?\n\s*\})", pub_script, flags=re.DOTALL)
    assert m_fn, "Could not extract is_older_ci_tag function"
    fn_block = m_fn.group(1)
    check_prune = fn_block + """
set -euo pipefail
is_older_ci_tag v1.0.2-ci.3.aaa1111 v1.0.2-ci.4.bbb2222
is_older_ci_tag v1.0.2-ci.9.aaa1111 v1.0.2-ci.10.bbb2222
! is_older_ci_tag v1.0.2-ci.10.aaa1111 v1.0.2-ci.9.bbb2222
! is_older_ci_tag v1.0.2-ci.4.aaa1111 v1.0.2-ci.4.bbb2222
! is_older_ci_tag v1.0.2 v1.0.3-ci.1.bbb2222
! is_older_ci_tag v1.0.2-alpha.1 v1.0.2-ci.4.bbb2222
is_older_ci_tag v1.0.1-ci.99.aaa1111 v1.0.2-ci.1.bbb2222
"""
    proc = subprocess.run(["bash", "-c", check_prune], capture_output=True, text=True)
    assert proc.returncode == 0, f"is_older_ci_tag failed:\n{proc.stderr}"
    print("OK is_older_ci_tag cases")

    # Verify optional google-services.json decoding skips when empty, validates JSON, and cleans up on error.
    gs_script = release_blocks["Decode optional google-services.json"]
    with tempfile.TemporaryDirectory() as td:
        out_file = Path(td) / "gh_out"
        sys_path = subprocess.check_output(["sh", "-c", "printf %s \"$PATH\""], text=True)
        base_gs_env = {"PATH": sys_path, "GITHUB_OUTPUT": str(out_file)}
        out_file.write_text("", encoding="utf-8")
        p_empty = subprocess.run(["bash", "-c", gs_script], cwd=td, env={**base_gs_env, "GOOGLE_SERVICES_JSON_BASE64": ""}, capture_output=True, text=True)
        assert p_empty.returncode == 0 and not (Path(td) / "app/google-services.json").exists(), p_empty.stderr
        assert "created=true" not in out_file.read_text(encoding="utf-8")

        import base64
        valid_b64 = base64.b64encode(b'{"project_info":{"project_id":"demo"},"client":[{"client_info":{}}]}').decode()
        out_file.write_text("", encoding="utf-8")
        p_ok = subprocess.run(["bash", "-c", gs_script], cwd=td, env={**base_gs_env, "GOOGLE_SERVICES_JSON_BASE64": valid_b64}, capture_output=True, text=True)
        assert p_ok.returncode == 0 and (Path(td) / "app/google-services.json").is_file(), p_ok.stderr
        assert "created=true" in out_file.read_text(encoding="utf-8")

        bad_b64 = base64.b64encode(b'{"not_firebase":true}').decode()
        p_bad = subprocess.run(["bash", "-c", gs_script], cwd=td, env={**base_gs_env, "GOOGLE_SERVICES_JSON_BASE64": bad_b64}, capture_output=True, text=True)
        assert p_bad.returncode != 0 and not (Path(td) / "app/google-services.json").exists()
        print("OK optional google-services.json cases")


if __name__ == "__main__":
    main()

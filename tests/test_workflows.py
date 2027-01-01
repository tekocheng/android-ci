#!/usr/bin/env python3
"""Validate reusable workflow YAML hygiene, shell syntax, version math, and CI pruning."""

from pathlib import Path
import re
import subprocess
import tempfile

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

        tag = run_resolve({"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v1.0.2"})
        assert tag["release_tag"] == "v1.0.2" and tag["is_prerelease"] == "false" and tag["should_publish"] == "true", tag

        run_resolve({"INPUT_VER": "1.0.2;rm -rf /"}, expect_ok=False)
        print("OK resolve version cases")

    # Verify input validation rejects unsafe patterns and accepts valid ones.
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

    # Extract and test is_older_ci_tag directly from the publish script.
    pub_script = release_blocks["Publish GitHub Release and prune older CI prereleases"]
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


if __name__ == "__main__":
    main()

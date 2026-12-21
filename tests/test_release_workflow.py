"""static checks on .github/workflows/release.yml and cli version flags."""

import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release.yml"
NOTES = ROOT / ".github/release-notes.md"
MAKEFILE = ROOT / "Makefile"
SHA_USES = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")
FULL_SHA = re.compile(r"^[^@]+@[0-9a-f]{40}$")
BAD_TAG_GLOB = re.compile(r"v\[0-9\]\+")
BINARIES = ("human-cdp", "human-serve")
CANONICAL_TARGETS = (
    "build",
    "lint",
    "test",
    "test-e2e",
    "precommit",
    "bump",
    "release",
    "clean",
    "clean-intermediates",
)


class ReleaseWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")

    def test_exists_and_ascii(self):
        self.assertTrue(WORKFLOW.is_file())
        self.assertTrue(self.text.isascii(), "workflow must be ASCII only")

    def test_tag_glob_and_regex_check(self):
        top = self.text.split("\njobs:", 1)[0]
        self.assertIsNone(
            BAD_TAG_GLOB.search(top),
            "github actions tag filters use glob syntax, not regex '+'",
        )
        self.assertIn("v[0-9]*.[0-9]*.[0-9]*", top)
        self.assertIn(r"^v[0-9]+\.[0-9]+\.[0-9]+$", self.text)

    def test_actions_pinned_to_full_sha(self):
        uses = [m.group(1) for line in self.text.splitlines() if (m := SHA_USES.match(line))]
        self.assertTrue(uses, "expected at least one uses: step")
        for ref in uses:
            self.assertRegex(ref, FULL_SHA, f"action not pinned to 40-char sha: {ref}")

    def test_concurrency_and_least_privilege(self):
        self.assertIn("cancel-in-progress: false", self.text)
        top = self.text.split("\njobs:", 1)[0]
        self.assertIn("contents: read", top)
        self.assertNotIn("contents: write", top)

    def test_no_workflow_level_secrets(self):
        top = self.text.split("\njobs:", 1)[0]
        self.assertNotIn("secrets.", top, "scope secrets to individual steps, not workflow env")

    def test_manifest_version_matches_tag(self):
        self.assertIn("GITHUB_REF_NAME#v", self.text, "check job must verify manifest version == tag")
        manifest = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))
        version = manifest.get("package", {}).get("version") or manifest.get("workspace", {}).get("package", {}).get(
            "version"
        )
        self.assertTrue(version, "Cargo.toml must define package or workspace.package version")

    def test_no_build_rs_version_override(self):
        for crate in ("core", "cdp"):
            self.assertFalse((ROOT / crate / "build.rs").exists(), f"{crate}/build.rs override should be removed")

    def test_mise_and_deterministic_builds(self):
        self.assertIn('MISE_AUTO_INSTALL: "0"', self.text)
        self.assertIn("install_args: rust", self.text)
        self.assertIn("--remap-path-prefix=", self.text)
        for line in self.text.splitlines():
            if "cargo build" in line:
                self.assertIn("--locked", line)

    def test_uses_gh_release_and_checksums(self):
        self.assertNotIn("softprops/action-gh-release", self.text)
        self.assertIn("gh release create", self.text)
        self.assertIn("--verify-tag", self.text)
        self.assertIn("--generate-notes", self.text)
        self.assertIn("SHA256SUMS", self.text)

    def test_publish_prepends_release_notes_and_reap_layout(self):
        publish = self.text.split("\n  publish:\n", 1)[1]
        self.assertIn("actions/checkout@", publish, "publish job must checkout to read .github/release-notes.md")
        self.assertIn(".github/release-notes.md", publish)
        self.assertIn('--notes "$(cat .github/release-notes.md)" --generate-notes', publish)
        self.assertIn('name="${bin}-${GITHUB_REF_NAME}-${{ matrix.target }}"', self.text)
        self.assertIn('tar -C dist -czf "dist/${name}.tar.gz" "${name}"', self.text)

    def test_release_notes_template(self):
        self.assertTrue(NOTES.is_file(), ".github/release-notes.md must exist")
        notes = NOTES.read_text(encoding="utf-8")
        self.assertTrue(notes.isascii(), ".github/release-notes.md must be ASCII only")
        self.assertIn("## install", notes)
        self.assertIn("## quick start", notes)
        self.assertIn("reap install -a 'human-cdp-*' github.com/khimaros/libhuman", notes)
        self.assertIn("reap install -a 'human-serve-*' github.com/khimaros/libhuman", notes)
        self.assertIn("SHA256SUMS", notes)

    def test_makefile_canonical_targets(self):
        makefile = MAKEFILE.read_text(encoding="utf-8")
        for target in CANONICAL_TARGETS:
            self.assertRegex(makefile, rf"(?m)^{re.escape(target)}:", f"Makefile missing target: {target}")


class VersionFlagTest(unittest.TestCase):
    def test_release_binaries_report_version(self):
        manifest = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))
        expected = manifest.get("package", {}).get("version") or manifest.get("workspace", {}).get("package", {}).get(
            "version", ""
        )
        for name in BINARIES:
            binary = ROOT / "target" / "release" / name
            for flag in ("--version", "-V"):
                with self.subTest(binary=name, flag=flag):
                    result = subprocess.run([binary, flag], capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), f"{name} {expected}")


class BumpTest(unittest.TestCase):
    def test_bump_defaults_to_minor_and_supports_level_and_explicit_version(self):
        script = ROOT / "scripts" / "bump.py"
        self.assertTrue(script.is_file(), "scripts/bump.py must exist")
        with tempfile.TemporaryDirectory() as tmp:
            temp = pathlib.Path(tmp)
            for name in ("Cargo.toml", "Cargo.lock"):
                shutil.copy2(ROOT / name, temp / name)
            for crate in ("core", "cdp"):
                shutil.copytree(ROOT / crate, temp / crate)
            result = subprocess.run(
                ["python3", str(script), "--root", str(temp)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("git tag v0.2.0", result.stdout)
            bumped = tomllib.loads((temp / "Cargo.toml").read_text(encoding="utf-8"))
            self.assertEqual(bumped["workspace"]["package"]["version"], "0.2.0")
            lock = (temp / "Cargo.lock").read_text(encoding="utf-8")
            self.assertIn('name = "libhuman-core"\nversion = "0.2.0"', lock)
            self.assertIn('name = "human-cdp"\nversion = "0.2.0"', lock)

            patch = subprocess.run(
                ["python3", str(script), "--root", str(temp), "--level", "patch"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(patch.returncode, 0, patch.stderr)
            self.assertEqual(
                tomllib.loads((temp / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["version"],
                "0.2.1",
            )

            explicit = subprocess.run(
                ["python3", str(script), "--root", str(temp), "--version", "1.0.0"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(explicit.returncode, 0, explicit.stderr)
            self.assertEqual(
                tomllib.loads((temp / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["version"],
                "1.0.0",
            )

    def test_bump_works_with_empty_cargo_home(self):
        script = ROOT / "scripts" / "bump.py"
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as empty_cargo:
            temp = pathlib.Path(tmp)
            for name in ("Cargo.toml", "Cargo.lock"):
                shutil.copy2(ROOT / name, temp / name)
            for crate in ("core", "cdp"):
                shutil.copytree(ROOT / crate, temp / crate)
            before_lock = (temp / "Cargo.lock").read_text(encoding="utf-8")
            env = {**os.environ, "CARGO_HOME": empty_cargo}
            result = subprocess.run(
                ["python3", str(script), "--root", str(temp)],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            after_lock = (temp / "Cargo.lock").read_text(encoding="utf-8")
            self.assertIn('name = "libhuman-core"\nversion = "0.2.0"', after_lock)
            self.assertIn('name = "human-cdp"\nversion = "0.2.0"', after_lock)
            serde_before = re.search(r'name = "serde_json"\nversion = "([^"]+)"', before_lock)
            serde_after = re.search(r'name = "serde_json"\nversion = "([^"]+)"', after_lock)
            self.assertIsNotNone(serde_before)
            self.assertEqual(serde_before.group(1), serde_after.group(1))


if __name__ == "__main__":
    unittest.main()

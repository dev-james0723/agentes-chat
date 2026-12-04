import os
import hashlib
from pathlib import Path
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import install_observer as installer


class InstallerImportTests(unittest.TestCase):
    def test_import_does_not_install_or_write_home(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            (home / ".local/bin").mkdir(parents=True)
            result = subprocess.run(
                [sys.executable, "-B", "-c", "import install_observer"],
                cwd=Path(__file__).parent,
                env={**os.environ, "HOME": str(home)},
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((home / ".local/share/james-cloud-compute").exists())
            self.assertFalse((home / "Library").exists())


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # macOS tempfile may return /var/... while its canonical path is /private/var/....
        # Managed release paths deliberately reject aliases, including in legacy fixtures.
        temporary_root = Path(self.temporary.name).resolve()
        self.home = temporary_root / "home"
        self.source = temporary_root / "source"
        self.home.mkdir()
        self.source.mkdir()
        self.python = Path(sys.executable).resolve()
        self.base = self.home / ".local/share/james-cloud-compute"
        self.releases = self.base / "releases"
        for root in installer.SKILL_ROOTS:
            (self.home / root).mkdir(parents=True)
        for name, relative in installer.SOURCES.items():
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("new-source " + name + "\n")
        self.paths = installer.paths_for(self.home)

    def run_install(self, **kwargs):
        return installer.install(source=self.source, home=self.home, python=self.python, **kwargs)

    def legacy_install(self, names=None):
        files = {name: ("legacy-source " + name + "\n").encode()
                 for name in (installer.LEGACY_FILES if names is None else names)}
        release = self.releases / installer.digest_files(files)[:16]
        release.mkdir(parents=True)
        for name, body in files.items():
            path = release / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
            path.chmod(0o600)
        for name, value in installer.layout(release, self.python).items():
            installer.atomic_replace(self.paths[name], None, value)
        return release

    def snapshots(self):
        return {name: installer.snapshot(path) for name, path in self.paths.items()}

    def assert_layout(self, release):
        self.assertEqual(self.snapshots(), installer.layout(release, self.python))

    def test_first_install_contains_complete_runtime_and_preserves_policy(self):
        policy = self.home / ".local/state/ac-compute-hub/owner-policy.json"
        policy.parent.mkdir(parents=True)
        policy.write_bytes(b"existing owner policy must remain unchanged\n")
        result = self.run_install()
        release = Path(result["release"])
        self.assertEqual(result["state"], "installed")
        self.assertTrue(result["verified"])
        self.assertFalse(result["dispatch_changed"])
        self.assertTrue(result["observer_reload_required"])
        self.assert_layout(release)
        manifest = json.loads((release / installer.MANIFEST).read_text())
        self.assertEqual(set(manifest["files"]), set(installer.SOURCES))
        self.assertEqual(installer.verify_release(release, self.releases), result["digest"])
        self.assertEqual(policy.read_bytes(), b"existing owner policy must remain unchanged\n")
        plist = plistlib.loads(self.paths["plist"].read_bytes())
        self.assertEqual(plist["StartInterval"], 60)
        self.assertEqual(plist["ProgramArguments"][3:], ["observe", "--refresh-provider", "--scheduled"])

    def test_install_is_idempotent(self):
        first = self.run_install()
        before = self.snapshots()
        second = self.run_install()
        self.assertEqual(second["state"], "unchanged")
        self.assertEqual(second["release"], first["release"])
        self.assertFalse(second["observer_reload_required"])
        self.assertEqual(self.snapshots(), before)

    def test_legacy_upgrade_and_explicit_rollback(self):
        old = self.legacy_install()
        old_bytes = {str(p.relative_to(old)): p.read_bytes()
                     for p in old.rglob("*") if p.is_file()}
        result = self.run_install()
        self.assertNotEqual(result["release"], str(old))
        self.assertEqual(result["previous_release"], str(old))
        self.assert_layout(Path(result["release"]))
        self.assertEqual({str(p.relative_to(old)): p.read_bytes()
                          for p in old.rglob("*") if p.is_file()}, old_bytes)
        rolled_back = self.run_install(rollback=old.name)
        self.assertEqual(rolled_back["state"], "rolled_back")
        self.assert_layout(old)
        self.assertTrue(Path(result["release"]).is_dir())

    def test_next_version_upgrade_verifies_new_manifest(self):
        first = self.run_install()
        (self.source / "cloud_router.py").write_text("updated router\n")
        second = self.run_install()
        self.assertNotEqual(first["release"], second["release"])
        self.assert_layout(Path(second["release"]))
        self.assertTrue(Path(first["release"]).is_dir())

    def manifested_v1_1(self):
        old = self.legacy_install(installer.V1_1_FILES)
        files = {name: (old / name).read_bytes() for name in installer.V1_1_FILES}
        manifest = {"schema": 1, "digest": installer.digest_files(files),
                    "files": {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}}
        (old / installer.MANIFEST).write_text(json.dumps(manifest))
        return old

    def test_v1_1_manifest_upgrades_to_hybrid_and_remains_rollbackable(self):
        old = self.manifested_v1_1()
        result = self.run_install()
        self.assertEqual(result["previous_release"], str(old))
        release = Path(result["release"])
        for name in ("agent_recipe.py", "antigravity_worker.py", "cloud_capabilities.py"):
            self.assertTrue((release / "scripts" / name).is_file())
        self.run_install(rollback=old.name)
        self.assert_layout(old)

    def test_v1_1_manifest_cannot_hide_tampered_or_missing_helpers(self):
        old = self.manifested_v1_1()
        (old / "scripts/recipe_prepare.py").write_text("changed\n")
        before = self.snapshots()
        with self.assertRaisesRegex(installer.InstallError, "content drift"):
            self.run_install()
        self.assertEqual(before, self.snapshots())

    def test_three_file_observer_legacy_upgrade_and_rollback(self):
        # The observed initial installation predates the packaged GPU smoke helper.
        names = {"SKILL.md", "scripts/cloud_router.py", "scripts/compute_hub.py"}
        old = self.legacy_install(names)
        expected_digest = installer.digest_files({name: (old / name).read_bytes() for name in names})
        self.assertEqual(old.name, expected_digest[:16])
        result = self.run_install()
        self.assertEqual(result["previous_release"], str(old))
        self.assert_layout(Path(result["release"]))
        self.assertEqual(set(json.loads((Path(result["release"]) / installer.MANIFEST).read_text())["files"]),
                         set(installer.SOURCES))
        rolled_back = self.run_install(rollback=old.name)
        self.assertEqual(rolled_back["state"], "rolled_back")
        self.assert_layout(old)
        self.assertEqual(installer.verify_release(old, self.releases), expected_digest)
        self.assertFalse((old / "scripts/gpu_smoke.py").exists())

    def test_missing_smoke_from_four_file_release_is_not_observer_legacy(self):
        old = self.legacy_install()
        (old / "scripts/gpu_smoke.py").unlink()
        before = self.snapshots()
        with self.assertRaisesRegex(installer.InstallError, "content drift"):
            self.run_install()
        self.assertEqual(self.snapshots(), before)

    def test_new_manifest_cannot_claim_incomplete_legacy_package(self):
        import hashlib
        old = self.legacy_install()
        files = {name: (old / name).read_bytes() for name in installer.LEGACY_FILES}
        manifest = {"schema": 1, "digest": installer.digest_files(files),
                    "files": {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}}
        (old / installer.MANIFEST).write_text(json.dumps(manifest))
        before = self.snapshots()
        with self.assertRaisesRegex(installer.InstallError, "release file set changed"):
            self.run_install()
        self.assertEqual(self.snapshots(), before)

    def test_legacy_content_drift_rejected_before_switch(self):
        old = self.legacy_install()
        (old / "scripts/cloud_router.py").write_text("unreviewed modified code\n")
        before = self.snapshots()
        with self.assertRaisesRegex(installer.InstallError, "content drift"):
            self.run_install()
        self.assertEqual(self.snapshots(), before)
        self.assertEqual(len(list(self.releases.iterdir())), 1)

    def test_unmanaged_skill_directory_rejected(self):
        self.paths["skill:.claude/skills"].mkdir()
        with self.assertRaises((installer.InstallError, IsADirectoryError)):
            self.run_install()
        self.assertTrue(self.paths["skill:.claude/skills"].is_dir())
        self.assertFalse(self.paths["entry"].exists())

    def test_changed_launcher_and_observer_schedule_rejected(self):
        self.legacy_install()
        original = self.paths["entry"].read_bytes()
        self.paths["entry"].write_text("#!/bin/sh\necho user script\n")
        with self.assertRaisesRegex(installer.InstallError, "launcher"):
            self.run_install()
        self.paths["entry"].write_bytes(original)
        plist = plistlib.loads(self.paths["plist"].read_bytes())
        plist["StartInterval"] = 120
        self.paths["plist"].write_bytes(plistlib.dumps(plist))
        with self.assertRaisesRegex(installer.InstallError, "installation drift"):
            self.run_install()
        self.assertEqual(plistlib.loads(self.paths["plist"].read_bytes())["StartInterval"], 120)

    def fail_replace(self, failure):
        real_replace = os.replace
        calls = 0

        def replace(source, destination):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise failure
            return real_replace(source, destination)
        return mock.patch.object(installer.os, "replace", side_effect=replace)

    def test_partial_switch_failure_restores_entire_previous_layout(self):
        old = self.legacy_install()
        before = self.snapshots()
        with self.fail_replace(OSError("injected replacement failure")):
            with self.assertRaisesRegex(OSError, "injected"):
                self.run_install()
        self.assertEqual(self.snapshots(), before)
        self.assert_layout(old)
        self.assertFalse((self.base / "install-transaction.json").exists())

    def test_failed_first_install_restores_absent_paths(self):
        with self.fail_replace(OSError("injected first-install failure")):
            with self.assertRaisesRegex(OSError, "injected"):
                self.run_install()
        self.assertTrue(all(value is None for value in self.snapshots().values()))
        self.assertFalse((self.base / "install-transaction.json").exists())

    def test_interrupted_switch_is_reconciled_on_next_install(self):
        old = self.legacy_install()
        with self.fail_replace(KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.run_install()
        self.assertTrue((self.base / "install-transaction.json").is_file())
        result = self.run_install()
        self.assertTrue(result["recovered_interrupted_install"])
        self.assertEqual(result["previous_release"], str(old))
        self.assert_layout(Path(result["release"]))
        self.assertFalse((self.base / "install-transaction.json").exists())

    def test_interrupted_switch_with_unknown_edit_is_preserved(self):
        self.legacy_install()
        with self.fail_replace(KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.run_install()
        self.paths["entry"].write_text("#!/bin/sh\necho concurrent owner edit\n")
        before = self.snapshots()
        with self.assertRaisesRegex(installer.InstallError, "preserve for reconciliation"):
            self.run_install()
        self.assertEqual(self.snapshots(), before)
        self.assertTrue((self.base / "install-transaction.json").exists())

    def test_missing_required_runtime_helper_fails_before_switch(self):
        self.legacy_install()
        (self.source / "recipe_prepare.py").unlink()
        before = self.snapshots()
        with self.assertRaises(FileNotFoundError):
            self.run_install()
        self.assertEqual(self.snapshots(), before)

    def test_unknown_file_or_symlink_in_release_is_rejected(self):
        old = self.legacy_install()
        extra = old / "unexpected.py"
        extra.write_text("extra source\n")
        with self.assertRaisesRegex(installer.InstallError, "unrecognized legacy"):
            self.run_install()
        extra.unlink()
        extra.symlink_to(self.source / "owner_setup.py")
        with self.assertRaisesRegex(installer.InstallError, "symlink in managed release"):
            self.run_install()

    def test_rollback_name_cannot_escape_managed_releases(self):
        self.legacy_install()
        before = self.snapshots()
        with self.assertRaisesRegex(installer.InstallError, "exact managed release"):
            self.run_install(rollback="../../elsewhere")
        self.assertEqual(self.snapshots(), before)


if __name__ == "__main__":
    unittest.main()

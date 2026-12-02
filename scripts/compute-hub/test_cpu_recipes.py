"""Bounded CPU recipe regression tests; all provider operations are simulated."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

from compute_hub import (ColabTransport, ConfiguredWorker, Denied, Ledger,
                         Policy, Usage, load_owner_policy, load_reviewed_recipe,
                         verify_recipe_output)


def raw_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class CpuRecipes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        self.catalog = self.root / "recipes"
        self.catalog.mkdir(mode=0o700)
        self.account = "a" * 64
        self.now = 1800000000
        self.code = (b"import os\nfrom pathlib import Path\n"
                     b"data=(Path(os.environ['JCC_INPUT_DIR'])/'source.txt').read_bytes()\n"
                     b"(Path(os.environ['JCC_OUTPUT_DIR'])/'result.bin').write_bytes(data.upper())\n")
        self.data = b"public synthetic build input\n"
        self.manifest = {
            "version": 1, "data_class": "public", "consent_ref": None,
            "script": {"bytes": len(self.code), "sha256": sha(self.code)},
            "inputs": [{"name": "source.txt", "bytes": len(self.data), "sha256": sha(self.data)}],
            "outputs": [{"name": "result.bin", "max_bytes": 4096}],
            "gpus": ["CPU"], "wall_seconds": 120,
        }
        self.recipe = self.write_recipe()
        self.runtime = {"kind": "CPU", "system": "Linux", "machine": "x86_64",
                        "cpu_count": 2, "memory_bytes": 8 * 1024**3,
                        "cuda_used": False, "gpu_device_count": 0}

    def write_recipe(self):
        raw = raw_json(self.manifest)
        recipe = "recipe-" + sha(raw)
        target = self.catalog / recipe
        target.mkdir(mode=0o700)
        (target / "manifest.json").write_bytes(raw)
        (target / "job.py").write_bytes(self.code)
        (target / "inputs").mkdir(mode=0o700)
        (target / "inputs" / "source.txt").write_bytes(self.data)
        return recipe

    def policy(self):
        return Policy(self.account, "2026-11", 10000, 1, True, self.now,
                      (("CPU", 1000),), (self.recipe,), True)

    def receipt(self, runtime=None):
        raw = raw_json({"gpu": "CPU", "runtime": runtime or self.runtime,
                        "recipe": self.recipe,
                        "outputs": [{"name": "result.bin", "bytes": len(self.data),
                                     "sha256": sha(self.data.upper())}]})
        return "JCC_RESULT=" + raw.decode() + "\nJCC_SHA256=" + sha(raw)

    def transport(self, bad_runtime=False, corrupt_download=False):
        """Execute generated remote scripts in a temporary simulated Linux VM."""
        remote = self.root / "remote"
        remote.mkdir(mode=0o700)
        devices = remote / "devices"
        devices.mkdir()
        t = object.__new__(ColabTransport)
        t.root = self.root
        t.recipe_catalog = self.catalog
        t.config = {"version": 3, "gpu_reserves_mcu": {"CPU": 1000},
                    "account_sha256": self.account}
        t.preflight = Mock(return_value=(self.account, Usage(100000, 0, 0)))
        t.identity = Mock(return_value=self.account)
        t._session_file = Mock(return_value=self.root / "session.json")
        t.cleanup = Mock(return_value=True)
        calls = []
        scripts = {}

        def call(args, timeout=8):
            calls.append(args)
            command = args[2]
            if command == "exec":
                source = Path(args[args.index("-f") + 1])
                code = source.read_text()
                scripts[source.name] = code
                if source.name == "bootstrap.py" and bad_runtime:
                    return subprocess.CompletedProcess(args, 0,
                        "JCC_CPU=" + json.dumps({**self.runtime, "gpu_device_count": 1}), "")
                # Only the simulated VM's path and OS view differ. The actual
                # runner performs real hash checks and a real child process.
                code = code.replace("/content", str(remote))
                code = code.replace("Path('/dev')", "Path(" + repr(str(devices)) + ")")
                prefix = "import platform\nplatform.system=lambda: 'Linux'\n"
                return subprocess.run([sys.executable, "-c", prefix + code],
                                      capture_output=True, text=True, timeout=timeout)
            if command == "upload":
                destination = Path(args[-1].replace("/content", str(remote)))
                shutil.copyfile(args[-2], destination)
            elif command == "download":
                source = Path(args[-2].replace("/content", str(remote)))
                if corrupt_download:
                    Path(args[-1]).write_bytes(b"corrupt")
                else:
                    shutil.copyfile(source, args[-1])
            return subprocess.CompletedProcess(args, 0, "", "")

        t._call = Mock(side_effect=call)
        return t, calls, scripts

    def test_cpu_manifest_and_v3_policy_are_explicit(self):
        self.assertEqual(load_reviewed_recipe(self.catalog, self.recipe)["gpus"], ["CPU"])
        p = self.root / "policy.json"
        data = {"version": 3, "billing_mode": "existing_cu_only", "account_sha256": self.account,
                "window": "2026-11", "cap_mcu": 10000, "expires_at": self.now + 120,
                "cli_sha256": "c" * 64, "recipe_sha256": "d" * 64,
                "artifact_root": str(self.root), "gpu_reserves_mcu": {"CPU": 1000},
                "recipe_ids": [self.recipe], "local_dispatch": "reviewed", "local_jobs": [],
                "account_evidence": {"kind": "paid_plan_receipt", "plan": "Google AI Ultra",
                                     "observed_at": self.now, "no_new_purchases": True}}
        p.write_bytes(raw_json(data))
        p.chmod(0o600)
        self.assertEqual(load_owner_policy(p, self.now)["gpu_reserves_mcu"], {"CPU": 1000})
        for key in ("recipe_ids", "local_dispatch", "local_jobs", "account_evidence"):
            del data[key]
        data["version"] = 2
        p.write_bytes(raw_json(data))
        with self.assertRaises(Denied):
            load_owner_policy(p, self.now)

    def test_cpu_receipt_requires_linux_and_observed_resources(self):
        result = verify_recipe_output(self.receipt(), "CPU", self.recipe, self.manifest)
        self.assertEqual(result["runtime"], self.runtime)
        for change in ({"system": "Darwin"}, {"cpu_count": 0}, {"cpu_count": True},
                       {"memory_bytes": 0}, {"cuda_used": True}, {"gpu_device_count": 1},
                       {"kind": "GPU"}, {"machine": ""}):
            with self.subTest(change=change), self.assertRaises(Denied):
                verify_recipe_output(self.receipt({**self.runtime, **change}),
                                     "CPU", self.recipe, self.manifest)
        with self.assertRaises(Denied):
            verify_recipe_output(self.receipt(), "T4", self.recipe, self.manifest)
        raw = raw_json({"gpu": "CPU", "recipe": self.recipe, "outputs": []})
        with self.assertRaises(Denied):
            verify_recipe_output("JCC_RESULT=" + raw.decode() + "\nJCC_SHA256=" + sha(raw),
                                 "CPU", self.recipe, self.manifest)

    def test_cpu_transport_executes_and_verifies_output_without_cuda(self):
        transport, calls, scripts = self.transport()
        outcome = transport.run_recipe("ac-smoke-" + "a" * 24, "CPU", self.recipe,
                                       "cpu-job", self.manifest, self.root)
        self.assertEqual(outcome.exit_code, 0)
        result = verify_recipe_output(outcome.stdout, "CPU", self.recipe, self.manifest)
        self.assertEqual(result["runtime"]["system"], "Linux")
        self.assertFalse(result["runtime"]["cuda_used"])
        self.assertEqual((self.root / "cpu-job-outputs" / "result.bin").read_bytes(),
                         self.data.upper())
        self.assertEqual(calls[0][2:], ["new", "-s", "ac-smoke-" + "a" * 24])
        self.assertTrue(all("--gpu" not in args for args in calls))
        for code in scripts.values():
            self.assertNotIn("import torch", code)
            self.assertNotIn("torch.cuda", code)

    def test_non_cpu_host_is_rejected_before_source_transfer(self):
        transport, calls, _ = self.transport(bad_runtime=True)
        with self.assertRaises(Denied):
            transport.run_recipe("ac-smoke-" + "a" * 24, "CPU", self.recipe,
                                 "cpu-job", self.manifest, self.root)
        self.assertEqual([call[2] for call in calls], ["new", "exec"])
        self.assertFalse((self.root / "cpu-job-outputs").exists())

    def test_cpu_corrupt_download_is_never_published(self):
        transport, calls, _ = self.transport(corrupt_download=True)
        with self.assertRaises(Denied):
            transport.run_recipe("ac-smoke-" + "a" * 24, "CPU", self.recipe,
                                 "cpu-job", self.manifest, self.root)
        self.assertFalse((self.root / "cpu-job-outputs").exists())
        self.assertEqual(calls[-1][2], "download")

    def test_cpu_worker_success_rechecks_artifacts_without_reallocation(self):
        transport, calls, _ = self.transport()
        ledger = Ledger(self.root / "ledger.sqlite")
        worker = ConfiguredWorker(self.policy(), self.now + 120, ledger, transport,
                                  self.root, clock=lambda: self.now)
        result = worker.submit("d" * 64, "CPU", "org", self.recipe)
        self.assertTrue(result["result_verified"])
        self.assertTrue(result["cleanup_verified"])
        self.assertEqual(ledger.get("d" * 64)["gpu"], "CPU")
        evidence = json.loads((self.root / result["artifact"]["name"]).read_bytes())
        self.assertEqual(evidence["runtime"]["system"], "Linux")
        count = len(calls)
        replay = worker.submit("d" * 64, "CPU", "org", self.recipe)
        self.assertTrue(replay["result_verified"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(calls), count)
        (self.root / ("d" * 64 + "-outputs") / "result.bin").write_bytes(b"changed")
        replay = worker.submit("d" * 64, "CPU", "org", self.recipe)
        self.assertFalse(replay["result_verified"])
        self.assertEqual(len(calls), count)

    def test_failed_cpu_job_cleans_up_and_does_not_replay(self):
        self.code = b"raise SystemExit(7)\n"
        self.manifest["script"] = {"bytes": len(self.code), "sha256": sha(self.code)}
        self.recipe = self.write_recipe()
        transport, calls, _ = self.transport()
        ledger = Ledger(self.root / "ledger.sqlite")
        worker = ConfiguredWorker(self.policy(), self.now + 120, ledger, transport,
                                  self.root, clock=lambda: self.now)
        first = worker.submit("b" * 64, "CPU", "org", self.recipe)
        self.assertFalse(first["result_verified"])
        self.assertTrue(first["cleanup_verified"])
        self.assertEqual(first["state"], "settlement_pending")
        self.assertFalse((self.root / ("b" * 64 + "-outputs")).exists())
        count = len(calls)
        second = worker.submit("b" * 64, "CPU", "org", self.recipe)
        self.assertFalse(second["result_verified"])
        self.assertTrue(second["replayed"])
        self.assertEqual(len(calls), count)
        transport.cleanup.assert_called_once()

    def test_cpu_never_routes_to_gpu_smoke_or_unapproved_runtime(self):
        transport = Mock()
        worker = ConfiguredWorker(self.policy(), self.now + 120,
                                  Ledger(self.root / "ledger.sqlite"), transport,
                                  self.root, clock=lambda: self.now)
        for runtime, recipe in (("CPU", "gpu-smoke"), ("T4", self.recipe)):
            with self.assertRaises(Denied):
                worker.submit("c" * 64, runtime, "org", recipe)
        transport.preflight.assert_not_called()
        transport.run.assert_not_called()
        transport.run_recipe.assert_not_called()

    def test_mixed_policy_cannot_allocate_cpu_for_gpu_smoke(self):
        from dataclasses import replace
        policy = replace(self.policy(), gpu_reserves=(("CPU", 1000), ("T4", 1000)))
        self.assertIn("gpu-smoke", policy.allowed_recipes)
        transport = Mock()
        worker = ConfiguredWorker(policy, self.now + 120,
                                  Ledger(self.root / "ledger.sqlite"), transport,
                                  self.root, clock=lambda: self.now)
        with self.assertRaises(Denied):
            worker.submit("e" * 64, "CPU", "org", "gpu-smoke")
        transport.preflight.assert_not_called()


if __name__ == "__main__":
    unittest.main()

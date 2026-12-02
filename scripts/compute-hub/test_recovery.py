"""Recovery can inspect/clean exact prior jobs without renewing authorization."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import compute_hub as hub


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.home.chmod(0o700)
        self.root = self.home / ".local/state/ac-compute-hub"
        self.root.mkdir(parents=True, mode=0o700)
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir(mode=0o700)
        self.cli = self.home / ".local/bin/colab"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("fixture CLI; never execute\n")
        self.cli.chmod(0o700)
        self.now = 1800000000
        self.account = "a" * 64
        self.job = "b" * 64
        self.policy_file = self.root / "owner-policy.json"
        self.config = {"version": 1, "billing_mode": "existing_cu_only",
                       "account_sha256": self.account, "window": "2026-11",
                       "cap_mcu": 2000, "expires_at": self.now - 1,
                       "cli_sha256": sha(self.cli.read_bytes()),
                       "recipe_sha256": sha((Path(hub.__file__).parent / "gpu_smoke.py").read_bytes()),
                       "artifact_root": str(self.artifacts)}
        self.write_config()
        self.ledger = hub.Ledger(self.root / "ledger.sqlite")
        self.ledger.db.chmod(0o600)
        self.policy = hub.Policy(self.account, "2026-11", 2000, 1, True, self.now - 120)

    def write_config(self):
        self.policy_file.write_text(json.dumps(self.config))
        self.policy_file.chmod(0o600)

    def create_running(self):
        self.ledger.reserve(self.policy, self.job, "gpu-smoke", "T4", 1000, self.now - 120, "owner-local")
        self.ledger.claim(self.job, self.policy, self.now - 120)

    def configured(self, **kwargs):
        with patch.object(hub.Path, "home", return_value=self.home), patch("time.time", return_value=self.now):
            return hub.configured_from_file(self.policy_file, **kwargs)

    def test_expired_policy_can_inspect_and_cleanup_but_never_dispatch(self):
        self.create_running()
        with self.assertRaises(hub.Denied):
            self.configured()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        self.assertFalse(recovery.policy.existing_cu_authorized)
        recovery.transport.cleanup = Mock(return_value=True)
        recovery.transport.run = Mock()
        self.assertEqual(recovery.inspect_job(self.job)["state"], "running")
        for submit in (lambda: recovery.submit(self.job, "T4", "owner-local"),
                       lambda: recovery.submit_local(self.job, "T4", "gpu-smoke")):
            with self.assertRaises(hub.Denied):
                submit()
        result = recovery.reconcile(self.job)
        self.assertTrue(result["cleanup_verified"])
        self.assertFalse(result["result_verified"])
        self.assertEqual(result["state"], "settlement_pending")
        recovery.transport.run.assert_not_called()
        self.assertEqual(self.ledger.snapshot(self.account)["reserved_mcu"], 1000)

    def test_recovery_object_never_dispatches_even_before_expiry(self):
        self.config["expires_at"] = self.now + 120
        self.write_config()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        recovery.transport.preflight = Mock(return_value=(self.account, hub.Usage(100000, 0, 0)))
        recovery.transport.run = Mock()
        with self.assertRaises(hub.Denied):
            recovery.submit(self.job, "T4", "owner-local")
        self.assertFalse(recovery.status()["dispatch_enabled"])
        catalog = hub.mcp_reply({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, worker=recovery)
        self.assertEqual([tool["name"] for tool in catalog["result"]["tools"]], ["compute_status"])
        recovery.transport.run.assert_not_called()

    def test_recovery_retains_policy_and_binary_pins(self):
        self.create_running()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        recovery.transport.cleanup = Mock(return_value=True)
        self.cli.write_text("changed CLI\n")
        with self.assertRaises(hub.Denied):
            recovery.inspect_job(self.job)
        with self.assertRaises(hub.Denied):
            recovery.reconcile(self.job)
        recovery.transport.cleanup.assert_not_called()
        self.cli.write_text("fixture CLI; never execute\n")
        self.config["window"] = "2026-12"
        self.write_config()
        with self.assertRaises(hub.Denied):
            recovery.reconcile(self.job)
        recovery.transport.cleanup.assert_not_called()

    def test_recovery_requires_existing_owned_ledger_and_exact_account(self):
        self.create_running()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        recovery.transport.cleanup = Mock(return_value=True)
        with self.assertRaises(hub.Denied):
            recovery.inspect_job("c" * 64)
        self.config["account_sha256"] = "d" * 64
        self.write_config()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        recovery.transport.cleanup = Mock(return_value=True)
        with self.assertRaises(hub.Denied):
            recovery.reconcile(self.job)
        recovery.transport.cleanup.assert_not_called()
        self.ledger.db.unlink()
        with self.assertRaises(hub.Denied):
            self.configured(recovery_only=True)
        self.assertFalse(self.ledger.db.exists())

    def test_old_account_evidence_allows_cleanup_only(self):
        self.create_running()
        self.config.update(version=3, gpu_reserves_mcu={"T4": 1000}, recipe_ids=[],
                           local_dispatch="off", local_jobs=[], expires_at=self.now - 40 * 86400,
                           account_evidence={"kind": "paid_plan_receipt", "plan": "Google AI Ultra",
                                             "observed_at": self.now - 60 * 86400,
                                             "no_new_purchases": True})
        self.write_config()
        with self.assertRaises(hub.Denied):
            self.configured()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        self.assertEqual(recovery.inspect_job(self.job)["account"], self.account)
        with self.assertRaises(hub.Denied):
            recovery.current()

    def test_recovery_does_not_require_custom_recipe_bundle(self):
        self.create_running()
        self.config.update(version=3, gpu_reserves_mcu={"T4": 1000},
                           recipe_ids=["recipe-" + "f" * 64], local_dispatch="reviewed",
                           local_jobs=[], expires_at=self.now + 120,
                           account_evidence={"kind": "paid_plan_receipt", "plan": "Google AI Ultra",
                                             "observed_at": self.now,
                                             "no_new_purchases": True})
        self.write_config()
        self.assertFalse((self.root / "recipes").exists())
        with self.assertRaises(hub.Denied):
            self.configured()
        recovery = self.configured(recovery_only=True)
        recovery.clock = lambda: self.now
        recovery.transport.cleanup = Mock(return_value=True)
        self.assertEqual(recovery.inspect_job(self.job)["state"], "running")
        self.assertTrue(recovery.reconcile(self.job)["cleanup_verified"])

    def worker_with_unknown_cleanup(self, success):
        transport = Mock()
        transport.preflight.return_value = (self.account, hub.Usage(100000, 0, 0))
        payload = json.dumps({"gpu": "Tesla T4", "cuda": True, "count": 1024,
                              "sum_squares": 357389824.0}, sort_keys=True)
        transport.run.return_value = hub.RunOutcome(0 if success else 7,
            "AC_GPU_RECEIPT=" + payload + "\nAC_GPU_SHA256=" + sha(payload.encode()))
        transport.cleanup.return_value = False
        policy = hub.Policy(self.account, "2026-11", 2000, 1, True, self.now)
        worker = hub.ConfiguredWorker(policy, self.now + 120, self.ledger, transport,
                                      self.artifacts, clock=lambda: self.now)
        initial = worker.submit(self.job, "T4", "owner-local")
        self.assertEqual(initial["state"], "unknown")
        transport.cleanup.return_value = True
        return worker, transport, initial

    def test_cleanup_reconciliation_updates_saved_success_receipt(self):
        worker, transport, initial = self.worker_with_unknown_cleanup(True)
        reconciled = worker.reconcile(self.job)
        self.assertTrue(reconciled["result_verified"])
        self.assertTrue(reconciled["cleanup_verified"])
        replay = worker.submit(self.job, "T4", "owner-local")
        self.assertTrue(replay["result_verified"])
        self.assertTrue(replay["cleanup_verified"])
        self.assertEqual(replay["artifact"], initial["artifact"])
        self.assertEqual(replay["state"], "settlement_pending")
        transport.run.assert_called_once()
        saved = json.loads(self.ledger.get(self.job)["result_receipt"])
        self.assertTrue(saved["cleanup_verified"])
        self.assertEqual(saved["state"], "settlement_pending")

    def test_cleanup_reconciliation_preserves_compute_failure(self):
        worker, transport, initial = self.worker_with_unknown_cleanup(False)
        reconciled = worker.reconcile(self.job)
        self.assertFalse(reconciled["result_verified"])
        self.assertEqual(reconciled["failure"], initial["failure"])
        replay = worker.submit(self.job, "T4", "owner-local")
        self.assertFalse(replay["result_verified"])
        self.assertTrue(replay["cleanup_verified"])
        self.assertEqual(replay["failure"], initial["failure"])
        transport.run.assert_called_once()

    def test_reviewed_local_mode_does_not_implicitly_authorize_smoke(self):
        recipe = "recipe-" + "f" * 64
        policy = hub.Policy(self.account, "2026-11", 2000, 1, True, self.now,
                            (("T4", 1000),), (recipe,), True)
        transport = Mock()
        transport.preflight.return_value = (self.account, hub.Usage(100000, 0, 0))
        transport.run.return_value = hub.RunOutcome(1, "")
        transport.cleanup.return_value = True
        worker = hub.ConfiguredWorker(policy, self.now + 120, self.ledger, transport,
                                      self.artifacts, clock=lambda: self.now,
                                      local_dispatch="reviewed")
        with self.assertRaises(hub.Denied):
            worker.submit_local(self.job, "T4", "gpu-smoke")
        transport.preflight.assert_not_called()
        transport.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()

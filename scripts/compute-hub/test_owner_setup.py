import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from compute_hub import ConfiguredWorker, Denied, Ledger, Policy, Usage, load_owner_policy
from recipe_prepare import prepare_recipe
import owner_setup


class OwnerPreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.root = self.home / "state"
        self.root.mkdir(mode=0o700)
        self.cli = self.home / ".local/bin/colab"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("fixture executable")
        self.account = "a" * 64
        self.now = int(time.time())
        self.evidence = self.home / "account-evidence.json"
        self.record = {"account_sha256": self.account, "account_evidence": {
            "kind": "paid_plan_receipt", "plan": "Google AI Ultra", "observed_at": self.now - 86400,
            "no_new_purchases": True}}
        self.evidence.write_text(json.dumps(self.record))
        self.evidence.chmod(0o600)
        self.source = self.home / "public.py"
        self.source.write_text("from pathlib import Path\nPath('result.txt').write_text('ok')\n")
        spec = {"version": 1, "script": str(self.source), "data_class": "public", "consent_ref": None,
                "inputs": [], "outputs": [{"name": "result.txt", "max_bytes": 100}],
                "runtimes": ["CPU"], "wall_seconds": 60}
        self.recipe = prepare_recipe(spec, self.root / "recipes")["recipe"]
        self.transport = Mock()
        self.transport.preflight.return_value = (self.account, Usage(1000000, 0, 0))
        for target, value in (("ROOT", self.root), ("ColabTransport", Mock(return_value=self.transport))):
            p = patch.object(owner_setup, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch("pathlib.Path.home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)

    def prepare(self, cap_mcu=1000, **kw):
        return owner_setup.prepare_reviewed(self.account, [self.recipe], ["CPU"], cap_mcu, 900,
                                             self.evidence, **kw)

    def active_policy(self, state=None):
        prepared = self.prepare(cap_mcu=3000)
        owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs")
        active = self.root / "owner-policy.json"
        config = load_owner_policy(active, self.now)
        ledger = Ledger(self.root / "ledger.sqlite", existing_only=True)
        policy = Policy(self.account, config["window"], 3000, 1, True, self.now,
                        (("CPU", 1000),), (self.recipe,), True)
        job = config["local_jobs"][0]["id"]
        if state:
            ledger.reserve(policy, job, self.recipe, "CPU", 1000, self.now, "owner-local")
            if state != "held":
                ledger.claim(job, policy, self.now)
            if state in ("unknown", "settlement_pending"):
                ledger.finish(job, state, receipt={"id": job, "state": state,
                    "result_verified": False, "cleanup_verified": state == "settlement_pending",
                    "failure": "fixture_result_not_verified"})
        return prepared["policy_sha256"], config, ledger, policy, job

    def test_draft_is_exact_bounded_and_preserves_evidence_date(self):
        result = self.prepare()
        self.assertEqual(result["state"], "draft_only")
        self.assertFalse((self.root / "owner-policy.json").exists())
        draft = self.root / ("owner-policy-draft-" + result["policy_sha256"] + ".json")
        policy = load_owner_policy(draft, self.now)
        self.assertEqual(policy["account_evidence"], self.record["account_evidence"])
        self.assertEqual(policy["local_dispatch"], "canary")
        self.assertEqual(policy["gpu_reserves_mcu"], {"CPU": 1000})
        self.assertEqual(policy["local_jobs"][0]["recipe"], self.recipe)
        self.assertEqual(policy["local_jobs"][0]["gpu"], "CPU")
        self.transport.run_recipe.assert_not_called()

    def test_activation_requires_matching_digest_and_scope(self):
        result = self.prepare()
        with self.assertRaises(Denied):
            owner_setup.activate(result["policy_sha256"], "reviewed-recipes")
        with self.assertRaises(Denied):
            owner_setup.activate("f" * 64, "one-time-reviewed-jobs")
        accepted = owner_setup.activate(result["policy_sha256"], "one-time-reviewed-jobs")
        self.assertEqual(accepted["state"], "activated_exact_reviewed_jobs")
        self.assertTrue((self.root / "ledger.sqlite").is_file())
        self.assertEqual((self.root / "ledger.sqlite").stat().st_mode & 0o777,0o600)
        active = self.root / "owner-policy.json"
        original = active.read_bytes()
        with self.assertRaises(Denied):
            owner_setup.activate(result["policy_sha256"], "one-time-reviewed-jobs")
        self.assertEqual(active.read_bytes(), original)

    def test_evidence_identity_and_date_are_not_synthesized(self):
        for record in ({**self.record, "account_sha256": "b" * 64},
                       {**self.record, "account_evidence": {**self.record["account_evidence"], "observed_at": self.now + 10}},
                       {**self.record, "account_evidence": {**self.record["account_evidence"], "observed_at": self.now - 31 * 86400}}):
            self.evidence.write_text(json.dumps(record))
            with self.assertRaises(Denied):
                self.prepare()
        self.assertFalse(list(self.root.glob("owner-policy-draft-*")))

    def test_runtime_eligibility_and_unidle_provider_reject(self):
        with self.assertRaises(Denied):
            owner_setup.prepare_reviewed(self.account, [self.recipe], ["T4"], 2000, 900, self.evidence)
        self.transport.preflight.return_value = (self.account, Usage(1000000, 100, 1))
        with self.assertRaises(Denied):
            self.prepare()
        self.assertFalse((self.root / "owner-policy.json").exists())

    def test_exact_replacement_archives_old_policy_and_preserves_ledger(self):
        old_hash, old, ledger, _, job = self.active_policy("settlement_pending")
        active = self.root / "owner-policy.json"
        old_raw = active.read_bytes()
        old_job = ledger.get(job)
        ledger_inode = ledger.db.stat().st_ino
        with self.assertRaises(Denied):
            self.prepare(cap_mcu=2000)
        prepared = self.prepare(cap_mcu=2000, replace_policy_sha256=old_hash)
        self.assertEqual(prepared["replace_policy_sha256"], old_hash)
        self.assertEqual(active.read_bytes(), old_raw)
        with self.assertRaises(Denied):
            owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs")
        accepted = owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs",
                                        replace_policy_sha256=old_hash)
        self.assertEqual(accepted["replaced_policy_sha256"], old_hash)
        self.assertEqual(owner_setup.sha(active.read_bytes()), prepared["policy_sha256"])
        self.assertEqual((self.root / ("owner-policy-retired-" + old_hash + ".json")).read_bytes(), old_raw)
        self.assertEqual(load_owner_policy(active, self.now)["window"], old["window"])
        self.assertEqual(ledger.get(job), old_job)
        self.assertEqual(ledger.db.stat().st_ino, ledger_inode)
        self.assertEqual(ledger.snapshot(self.account)["reserved_mcu"], 1000)

    def test_replacement_stale_hash_is_rejected_at_prepare_and_activation(self):
        old_hash, _, _, _, _ = self.active_policy()
        with self.assertRaises(Denied):
            self.prepare(replace_policy_sha256="f" * 64)
        prepared = self.prepare(replace_policy_sha256=old_hash)
        active = self.root / "owner-policy.json"
        changed = json.loads(active.read_bytes())
        changed["expires_at"] += 1
        active.write_bytes(owner_setup.raw_json(changed))
        before = active.read_bytes()
        with self.assertRaises(Denied):
            owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs",
                                 replace_policy_sha256=old_hash)
        self.assertEqual(active.read_bytes(), before)
        self.assertFalse((self.root / ("owner-policy-retired-" + old_hash + ".json")).exists())

    def test_replacement_denies_held_running_and_unknown_jobs(self):
        old_hash, _, ledger, policy, job = self.active_policy("held")
        for state in ("held", "running", "unknown"):
            if state == "running":
                ledger.claim(job, policy, self.now)
            if state == "unknown":
                ledger.finish(job, "unknown")
            with self.subTest(state=state), self.assertRaises(Denied):
                self.prepare(cap_mcu=3000, replace_policy_sha256=old_hash)
            self.assertEqual(ledger.get(job)["state"], state)

    def test_activation_rechecks_worker_jobs_and_provider_idle_state(self):
        old_hash, _, ledger, policy, _ = self.active_policy()
        prepared = self.prepare(cap_mcu=3000, replace_policy_sha256=old_hash)
        self.transport.preflight.return_value = (self.account, Usage(1000000, 100, 1))
        with self.assertRaises(Denied):
            owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs",
                                 replace_policy_sha256=old_hash)
        self.transport.preflight.return_value = (self.account, Usage(1000000, 0, 0))
        ledger.reserve(policy, "c" * 64, self.recipe, "CPU", 1000, self.now, "owner-local")
        with self.assertRaises(Denied):
            owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs",
                                 replace_policy_sha256=old_hash)
        self.assertEqual(owner_setup.sha((self.root / "owner-policy.json").read_bytes()), old_hash)

    def test_expired_policy_can_be_replaced_only_with_fresh_reviewed_draft(self):
        _, _, _, _, _ = self.active_policy("settlement_pending")
        active = self.root / "owner-policy.json"
        expired = json.loads(active.read_bytes())
        expired["expires_at"] = self.now - 60
        active.write_bytes(owner_setup.raw_json(expired))
        old_hash = owner_setup.sha(active.read_bytes())
        with self.assertRaises(Denied):
            load_owner_policy(active, self.now)
        prepared = self.prepare(cap_mcu=2000, replace_policy_sha256=old_hash)
        with self.assertRaises(Denied):
            owner_setup.activate(prepared["policy_sha256"], "reviewed-recipes",
                                 replace_policy_sha256=old_hash)
        self.assertEqual(owner_setup.sha(active.read_bytes()), old_hash)
        owner_setup.activate(prepared["policy_sha256"], "one-time-reviewed-jobs",
                             replace_policy_sha256=old_hash)
        self.assertGreater(load_owner_policy(active, self.now)["expires_at"], self.now)

    def test_replacement_cannot_change_account_or_reset_pending_budget(self):
        old_hash, _, ledger, policy, _ = self.active_policy("settlement_pending")
        ledger.reserve(policy, "c" * 64, self.recipe, "CPU", 1000, self.now, "owner-local")
        ledger.claim("c" * 64, policy, self.now)
        ledger.finish("c" * 64, "settlement_pending")
        for cap in (1000, 2000):
            with self.subTest(cap=cap), self.assertRaises(Denied):
                self.prepare(cap_mcu=cap, replace_policy_sha256=old_hash)
        self.assertEqual(ledger.snapshot(self.account)["reserved_mcu"], 2000)
        other = "b" * 64
        self.evidence.write_text(json.dumps({**self.record, "account_sha256": other}))
        self.transport.preflight.return_value = (other, Usage(1000000, 0, 0))
        with self.assertRaises(Denied):
            owner_setup.prepare_reviewed(other, [self.recipe], ["CPU"], 3000, 900,
                                         self.evidence, replace_policy_sha256=old_hash)
        self.assertEqual(owner_setup.sha((self.root / "owner-policy.json").read_bytes()), old_hash)

    def test_replacement_uses_same_worker_lock(self):
        old_hash, _, ledger, policy, _ = self.active_policy()
        worker = ConfiguredWorker(policy, self.now + 120, ledger, self.transport, self.root)
        with worker.exclusive():
            with self.assertRaises(Denied):
                self.prepare(replace_policy_sha256=old_hash)
        self.assertEqual(owner_setup.sha((self.root / "owner-policy.json").read_bytes()), old_hash)


if __name__ == "__main__":
    unittest.main()

import hashlib
import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import Mock

from compute_hub import (Denied, Ledger, Policy, Usage, RunOutcome,
                         ConfiguredWorker, mcp_reply, load_owner_policy)

class ConfiguredWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name).resolve()
        self.root.chmod(0o700)
        self.now=int(time.time())
        self.account="a"*64
        self.policy=Policy(self.account,"2026-11",2000,1,True,self.now)
        self.ledger=Ledger(self.root/"ledger.sqlite")
        self.transport=Mock()
        self.transport.preflight.return_value=(self.account,Usage(590000,0,0))
        data=json.dumps({"gpu":"Tesla T4","cuda":True,"count":1024,"sum_squares":357389824.0},sort_keys=True)
        self.transport.run.return_value=RunOutcome(0,"AC_GPU_RECEIPT="+data+"\nAC_GPU_SHA256="+hashlib.sha256(data.encode()).hexdigest())
        self.transport.cleanup.return_value=True
        self.worker=ConfiguredWorker(self.policy,self.now+120,self.ledger,self.transport,self.root,clock=lambda:self.now)

    def call(self,name,args):
        return mcp_reply({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}},worker=self.worker)

    def test_model_cannot_set_job_identity_or_upload_source(self):
        for args in ({"gpu":"T4","recipe":"gpu-smoke"},{"gpu":"T4","recipe":"gpu-smoke","job_id":"x"},
                     {"gpu":"T4","recipe":"gpu-smoke","_job_id":"a"*64,"script":"private"}):
            self.assertIn("error",self.call("compute_submit",args))
        self.transport.run.assert_not_called()

    def test_configured_worker_catalog_and_bounded_dispatch(self):
        tools=mcp_reply({"jsonrpc":"2.0","id":1,"method":"tools/list"},worker=self.worker)["result"]["tools"]
        self.assertEqual([x["name"] for x in tools],["compute_status","compute_submit"])
        self.assertNotIn("_job_id",tools[1]["inputSchema"]["properties"])
        args={"gpu":"T4","recipe":"gpu-smoke","_job_id":"a"*64,"_org_id":"org-a"}
        result=self.call("compute_submit",args)["result"]
        self.assertFalse(result.get("isError",False))
        data=json.loads(result["content"][0]["text"])
        self.assertEqual(data["state"],"settlement_pending")
        self.assertTrue(data["cleanup_verified"])
        self.assertTrue(data["result_verified"])
        self.call("compute_submit",args)
        self.transport.run.assert_called_once()

    def test_workspace_history_is_scoped_and_account_reserve_shared(self):
        self.ledger.reserve(self.policy,"a"*64,"gpu-smoke","T4",1000,self.now,"org-a")
        self.assertEqual(self.worker.status("org-b")["jobs"],[])
        self.assertEqual(self.worker.status("org-b")["reserved_mcu"],1000)
        self.assertEqual(self.worker.status("org-a")["jobs"][0]["id"],"a"*64)
        self.assertEqual(self.worker.status()["jobs"],[])

    def test_reconcile_and_submit_cannot_overlap(self):
        with self.worker.exclusive():
            with self.assertRaises(Denied):
                self.worker.submit("a"*64,"T4","org-a")
            with self.assertRaises(Denied):
                self.worker.reconcile("a"*64)
        self.transport.run.assert_not_called()

    def test_live_policy_revocation_disables_admission(self):
        def revoked(now): raise Denied("owner revoked")
        self.worker.policy_guard=revoked
        self.assertFalse(self.worker.status()["dispatch_enabled"])
        with self.assertRaises(Denied):
            self.worker.submit("a"*64,"T4","org-a")
        self.transport.run.assert_not_called()

    def test_expired_owner_policy_never_allocates(self):
        self.worker=ConfiguredWorker(self.policy,self.now-1,self.ledger,self.transport,self.root,clock=lambda:self.now)
        result=self.call("compute_submit",{"gpu":"T4","recipe":"gpu-smoke","_job_id":"b"*64,"_org_id":"org-a"})
        self.assertTrue(result["result"]["isError"])
        self.transport.run.assert_not_called()

    def test_policy_reader_refuses_extra_fields_bad_permissions_and_expiry(self):
        p=self.root/"policy.json"
        base={"version":1,"billing_mode":"existing_cu_only","account_sha256":self.account,
              "window":"2026-11","cap_mcu":2000,"expires_at":self.now+120,
              "cli_sha256":"b"*64,"recipe_sha256":"c"*64,"artifact_root":str(self.root)}
        for value in ({**base,"command":"/bin/sh"},{**base,"expires_at":self.now-1},{**base,"cap_mcu":0}):
            p.write_text(json.dumps(value)); p.chmod(0o600)
            with self.assertRaises(Denied):
                load_owner_policy(p,self.now)
        p.write_text(json.dumps(base));p.chmod(0o644)
        with self.assertRaises(Denied):
            load_owner_policy(p,self.now)
        p.chmod(0o600)
        self.assertEqual(load_owner_policy(p,self.now)["account_sha256"],self.account)

    def test_status_reports_actual_usage_and_held_credits_without_plan_claim(self):
        self.ledger.reserve(self.policy,"a"*64,"gpu-smoke","T4",1000,self.now)
        result=self.worker.status()
        self.assertEqual(result["balance_mcu"],590000)
        self.assertEqual(result["reserved_mcu"],1000)
        self.assertTrue(result["dispatch_enabled"])
        self.assertFalse(result["subscription_only_verified"])

if __name__=="__main__":
    unittest.main()

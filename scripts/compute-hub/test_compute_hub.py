import concurrent.futures
import pathlib
import tempfile
import subprocess
import json
import unittest
from compute_hub import (Usage, parse_usage, Policy, Ledger, Denied,
                         recovery_action, artifact_receipt, owned_stop_targets, probe_usage, mcp_reply,
                             SmokeExecutor, RunOutcome, verify_gpu_output)

class ComputeHubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.db = self.root / "ledger.sqlite"
        self.ledger = Ledger(self.db)
        self.policy = Policy("test-account", "2026-11", 1000, 2, True, 1000)
        self.now = 1000

    def test_readonly_probe_never_exposes_auth_details(self):
        def unauth(*args,**kwargs):
            return subprocess.CompletedProcess(args,1,"Enter the authorization code:", "https://secret.invalid/token")
        result=probe_usage(unauth)
        self.assertEqual(result["state"],"authorization_required")
        self.assertFalse(result["dispatch_enabled"])
        self.assertNotIn("secret.invalid",json.dumps(result))

    def test_readonly_probe_reports_balance_not_spending_permission(self):
        def success(*args,**kwargs):
            return subprocess.CompletedProcess(args,0,"Current balance: 198.20 compute units\nUsage rate: 0.00/hr\nActive assignments: 0","")
        result=probe_usage(success)
        self.assertEqual(result["balance_mcu"],198200)
        self.assertFalse(result["dispatch_enabled"])
        self.assertFalse(result["subscription_only_verified"])

    def test_mcp_catalog_has_no_paid_or_upload_tools(self):
        reply=mcp_reply({"jsonrpc":"2.0","id":1,"method":"tools/list"})
        self.assertEqual([t["name"] for t in reply["result"]["tools"]],["compute_status"])
        self.assertTrue(reply["result"]["tools"][0]["annotations"]["readOnlyHint"])

    def test_mcp_unknown_tool_and_extra_parameters_rejected(self):
        for params in ({"name":"run","arguments":{}},{"name":"compute_status","arguments":{"script":"secret"}}):
            result=mcp_reply({"jsonrpc":"2.0","id":2,"method":"tools/call","params":params})
            self.assertIn("error",result)

    def test_usage_parser_rejects_ambiguous_or_invalid_data(self):
        self.assertEqual(parse_usage("Current balance: 2.25 compute units\nUsage rate: 1.15/hr\nActive assignments: 0"), Usage(2250,1150,0))
        for bad in ("", "Current balance: NaN compute units\nUsage rate: 1.15/hr\nActive assignments: 0", "Current balance: -2.25 compute units\nUsage rate: 1.15/hr\nActive assignments: 0", "Current balance: 2.25 compute units\nCurrent balance: 99.00 compute units\nUsage rate: 1.15/hr\nActive assignments: 0"):
            with self.assertRaises(Denied):
                parse_usage(bad)

    def test_unverified_billing_and_nonpublic_recipe_are_denied(self):
        unverified = Policy("test-account","2026-11",1000,2,False,1000)
        for p, recipe, gpu in ((unverified,"gpu-smoke","T4"),(self.policy,"arbitrary-script","T4"),(self.policy,"gpu-smoke","H100")):
            with self.assertRaises(Denied):
                self.ledger.reserve(p, "job1", recipe, gpu, 600, self.now)

    def test_stale_billing_evidence_denied(self):
        with self.assertRaises(Denied):
            self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",600,self.now+301)

    def test_atomic_pool_admission_under_concurrency(self):
        def reserve(i):
            try:
                Ledger(self.db).reserve(self.policy,f"job{i}","gpu-smoke","T4",600,self.now)
                return True
            except Denied:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            result=list(pool.map(reserve,range(8)))
        self.assertEqual(sum(result),1)
        self.assertEqual(self.ledger.totals("test-account","2026-11")["held_mcu"],600)

    def test_idempotency_and_unknown_effect_fence(self):
        a=self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",600,self.now)
        b=self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",600,self.now)
        self.assertEqual(a,b)
        with self.assertRaises(Denied):
            self.ledger.reserve(self.policy,"job1","gpu-smoke","L4",600,self.now)
        self.ledger.finish("job1","unknown")
        with self.assertRaises(Denied):
            self.ledger.reserve(self.policy,"job2","gpu-smoke","T4",600,self.now)
        with self.assertRaises(Denied):
            self.ledger.finish("job1","released",0)

    def test_one_time_dispatch_claim_is_atomic(self):
        self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",400,self.now)
        def claim(_):
            try:
                Ledger(self.db).claim("job1",self.policy,self.now)
                return True
            except Denied:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(claim,range(8))),1)
        self.assertEqual(self.ledger.totals("test-account","2026-11")["held_mcu"],400)

    def test_running_job_cannot_release_on_unverified_timeout(self):
        self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",400,self.now)
        self.ledger.claim("job1",self.policy,self.now)
        with self.assertRaises(Denied):
            self.ledger.finish("job1","released",0)
        self.ledger.finish("job1","unknown")
        with self.assertRaises(Denied):
            self.ledger.reserve(self.policy,"job2","gpu-smoke","T4",100,self.now)

    def test_claim_requires_matching_fresh_policy(self):
        self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",400,self.now)
        for p, now in ((Policy("other","2026-11",1000,2,True,1000),1000),
                       (self.policy,1301),
                       (Policy("test-account","2026-11",1000,2,False,1000),1000)):
            with self.assertRaises(Denied):
                self.ledger.claim("job1",p,now)

    def test_settlement_releases_only_verified_consumption(self):
        self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",600,self.now)
        self.ledger.finish("job1","settled",200)
        self.ledger.reserve(self.policy,"job2","gpu-smoke","L4",600,self.now)
        self.assertEqual(self.ledger.totals("test-account","2026-11")["held_mcu"],800)

    def test_concurrency_limit_applies_across_billing_windows(self):
        p=Policy('test-account','2026-11',1000,1,True,1000)
        self.ledger.reserve(p,'job1','gpu-smoke','T4',100,self.now)
        next_month=Policy('test-account','2026-12',1000,1,True,1000)
        with self.assertRaises(Denied):
            self.ledger.reserve(next_month,'job2','gpu-smoke','T4',100,self.now)

    def test_completed_job_retains_reservation_pending_settlement(self):
        self.ledger.reserve(self.policy,"job1","gpu-smoke","T4",400,self.now)
        self.ledger.claim("job1",self.policy,self.now)
        self.ledger.finish("job1","settlement_pending")
        self.assertEqual(self.ledger.totals("test-account","2026-11")["held_mcu"],400)
        self.ledger.reserve(self.policy,"job2","gpu-smoke","L4",500,self.now)
        with self.assertRaises(Denied):
            self.ledger.reserve(self.policy,"job3","gpu-smoke","T4",200,self.now)

    def test_smoke_executor_rejects_parallel_provider_policy(self):
        from unittest.mock import Mock
        worker=SmokeExecutor(self.ledger,Mock(),self.root)
        with self.assertRaises(Denied):
            worker.submit(self.policy,"job1","T4",self.now)

    def test_smoke_dispatch_is_exactly_once_and_retains_budget(self):
        import hashlib
        from unittest.mock import Mock
        raw=json.dumps({"gpu":"Tesla T4","cuda":True,"count":1024,"sum_squares":357389824.0},sort_keys=True)
        output="AC_GPU_RECEIPT="+raw+"\nAC_GPU_SHA256="+hashlib.sha256(raw.encode()).hexdigest()
        transport=Mock()
        transport.preflight.return_value=("test-account",Usage(20000,0,0))
        transport.run.return_value=RunOutcome(0,output)
        transport.cleanup.return_value=True
        worker=SmokeExecutor(self.ledger,transport,self.root)
        result=worker.submit(Policy("test-account","2026-11",1000,1,True,1000),"job1","T4",self.now)
        self.assertEqual(result["state"],"settlement_pending")
        self.assertTrue(result["result_verified"])
        self.assertTrue(result["cleanup_verified"])
        self.assertEqual(self.ledger.totals("test-account","2026-11")["held_mcu"],1000)
        again=worker.submit(Policy("test-account","2026-11",1000,1,True,1000),"job1","T4",self.now)
        self.assertEqual(again["state"],"settlement_pending")
        transport.run.assert_called_once()
        transport.cleanup.assert_called_once()

    def test_unknown_effect_is_fenced_and_never_retried(self):
        from unittest.mock import Mock
        transport=Mock()
        transport.preflight.return_value=("test-account",Usage(20000,0,0))
        transport.run.side_effect=TimeoutError()
        transport.cleanup.return_value=False
        worker=SmokeExecutor(self.ledger,transport,self.root)
        result=worker.submit(Policy("test-account","2026-11",1000,1,True,1000),"job1","L4",self.now)
        self.assertEqual(result["state"],"unknown")
        self.assertFalse(result["cleanup_verified"])
        with self.assertRaises(Denied):
            worker.submit(Policy("test-account","2026-11",1000,1,True,1000),"job2","T4",self.now)
        transport.run.assert_called_once()

    def test_preflight_fails_closed_on_identity_or_assignment_change(self):
        from unittest.mock import Mock
        transport=Mock()
        worker=SmokeExecutor(self.ledger,transport,self.root)
        for evidence in (("foreign",Usage(20000,0,0)),("test-account",Usage(20000,100,1)),("test-account",Usage(999,0,0))):
            transport.preflight.return_value=evidence
            with self.assertRaises(Denied):
                worker.submit(Policy("test-account","2026-11",1000,1,True,1000),"job1","T4",self.now)
        transport.run.assert_not_called()

    def test_gpu_receipt_rejects_wrong_hardware_and_tampering(self):
        import hashlib
        raw=json.dumps({"gpu":"NVIDIA L4","cuda":True,"count":1024,"sum_squares":357389824.0},sort_keys=True)
        out="AC_GPU_RECEIPT="+raw+"\nAC_GPU_SHA256="+hashlib.sha256(raw.encode()).hexdigest()
        self.assertEqual(verify_gpu_output(out,"L4")["gpu"],"NVIDIA L4")
        for value, gpu in ((out,"T4"),(out+"\nAC_GPU_RECEIPT="+raw,"L4"),(out.replace("357389824","100"),"L4")):
            with self.assertRaises(Denied):
                verify_gpu_output(value,gpu)

    def test_cleanup_owned_sessions_only(self):
        self.assertEqual(owned_stop_targets({"ac-job-1"},{"ac-job-1","human-job","?"}),["ac-job-1"])

    def test_unknown_remote_effect_is_never_retried(self):
        self.assertEqual(recovery_action("unknown",0),"reconcile")
        self.assertEqual(recovery_action("before_allocation",0),"retry")
        self.assertEqual(recovery_action("before_allocation",1),"stop")
        self.assertEqual(recovery_action("allocated",0),"cleanup")

    def test_artifact_verification_and_path_boundary(self):
        f=self.root/"result.txt"
        f.write_bytes(b"AC synthetic result")
        import hashlib
        h=hashlib.sha256(f.read_bytes()).hexdigest()
        self.assertEqual(artifact_receipt(self.root,"result.txt",h,19)["sha256"],h)
        for name, digest, size in (("../outside",h,19),("result.txt","0"*64,19),("result.txt",h,18)):
            with self.assertRaises(Denied):
                artifact_receipt(self.root,name,digest,size)
        (self.root/"link").symlink_to(f)
        with self.assertRaises(Denied):
            artifact_receipt(self.root,"link",h,19)

if __name__ == "__main__":
    unittest.main()

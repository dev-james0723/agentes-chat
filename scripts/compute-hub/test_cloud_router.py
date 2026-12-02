import unittest
from cloud_router import Task, HostSample, decide
NOW=1800000000
LOW=HostSample(NOW,0.1,1)
HIGH=HostSample(NOW,1.4,4)
GOOD={"state":"balance_verified","observed_at":NOW,"balance_mcu":1000000,"rate_mcu":0,"active_assignments":0,"dispatch_enabled":True,"admission_ready":True,"subscription_only_verified":False,"existing_cu_policy_verified":True,"policy_expires_at":NOW+120,"unknown_jobs":0,"reserved_mcu":0,"allowed_gpus":["T4","L4","A100","H100","G4"]}
class RouterTests(unittest.TestCase):
    def decision(self,kind,host=LOW,provider=GOOD,**kw):
        return decide(Task(kind=kind,**kw),host,provider,NOW)
    def test_training_prefers_h100(self):
        r=self.decision("training",estimate_minutes=60)
        self.assertEqual(r["route"],"cloud_candidate")
        self.assertEqual(r["candidates"][0],"H100")
        self.assertFalse(r["allocated"])
    def test_vram_requirement_picks_g4(self):
        self.assertEqual(self.decision("inference",minimum_vram_gib=90)["candidates"],["G4"])
    def test_exact_gpu_not_silently_substituted(self):
        self.assertEqual(self.decision("training",mode="cloud",gpu="G4")["candidates"],["G4"])
        self.assertEqual(self.decision("cuda",mode="cloud",gpu="L4",minimum_vram_gib=40)["route"],"blocked")
    def test_unknown_gpu_rejected(self):
        with self.assertRaises(ValueError): Task(kind="training",gpu="B200")
    def test_load_does_not_migrate_native_or_private(self):
        self.assertEqual(self.decision("native",host=HIGH)["route"],"local")
        self.assertEqual(self.decision("embedding",host=HIGH,sensitivity="private")["route"],"defer")
        self.assertEqual(self.decision("training",mode="cloud",sensitivity="unknown")["route"],"blocked")
    def test_high_load_moves_eligible_work(self):
        self.assertEqual(self.decision("embedding",host=HIGH)["route"],"cloud_candidate")
        self.assertEqual(self.decision("embedding")["route"],"local")
        self.assertEqual(self.decision("general",host=HIGH)["route"],"blocked")
    def test_unverified_plan_blocks_even_with_balance(self):
        r=self.decision("training",provider={**GOOD,"existing_cu_policy_verified":False})
        self.assertEqual(r["route"],"blocked")
        self.assertIn("existing_cu_policy_unverified_or_expired",r["gates"])
        self.assertIn("H100",r["candidates"])
    def test_account_policy_is_distinct_from_credit_provenance(self):
        provider={**GOOD,"subscription_only_verified":False,"existing_cu_policy_verified":True,
                  "policy_expires_at":NOW+120}
        self.assertEqual(self.decision("training",provider=provider)["route"],"cloud_candidate")
        self.assertEqual(self.decision("training",provider={**provider,"policy_expires_at":NOW})["route"],"blocked")
    def test_stale_active_low_budget_block(self):
        for p in ({**GOOD,"observed_at":NOW-301},{**GOOD,"active_assignments":1},{**GOOD,"unknown_jobs":1},{**GOOD,"balance_mcu":9999},{**GOOD,"admission_ready":False}):
            self.assertEqual(self.decision("training",provider=p)["route"],"blocked")
    def test_allowed_gpu_scope_and_fallback(self):
        p={**GOOD,"allowed_gpus":["L4","T4"]}
        self.assertEqual(self.decision("training",provider=p,mode="cloud",gpu="G4")["route"],"blocked")
        r=self.decision("training",provider=p,mode="cloud",gpu="G4",allow_fallback=True)
        self.assertEqual(r["route"],"cloud_candidate")
        self.assertEqual(r["approved_candidates"],["L4","T4"])
    def test_automatic_recommendation_does_not_imply_native_approval(self):
        r=self.decision("training")
        self.assertTrue(r["requires_native_approval"])
        self.assertFalse(r["allocated"])
    def test_performance_mode_prioritizes_premium_candidates(self):
        self.assertEqual(self.decision("embedding",estimate_minutes=60,preference="performance")["candidates"][0],"G4")
        self.assertEqual(self.decision("embedding",estimate_minutes=60,preference="balanced")["candidates"][0],"L4")
    def test_non_finite_inputs_rejected(self):
        with self.assertRaises(ValueError): Task(kind="cuda",estimate_minutes=float("nan"))
        with self.assertRaises(ValueError): Task(kind="cuda",minimum_vram_gib=float("inf"))
    def test_provider_malformed_values_fail_closed(self):
        self.assertEqual(self.decision("training",provider={**GOOD,"balance_mcu":True})["route"],"blocked")
        self.assertEqual(self.decision("training",provider={**GOOD,"allowed_gpus":"H100"})["route"],"blocked")
    def test_general_builds_choose_cpu_without_requesting_gpu(self):
        provider={**GOOD,"allowed_gpus":["CPU"],"local_dispatch_enabled":True}
        for kind in ("general","data","build","test"):
            r=self.decision(kind,host=HIGH,provider=provider,mode="cloud")
            self.assertEqual(r["route"],"cloud_candidate")
            self.assertEqual(r["candidates"],["CPU"])
            self.assertEqual(r["approved_candidates"],["CPU"])
            self.assertFalse(r["allocated"])
        self.assertEqual(self.decision("build",host=HIGH,provider=GOOD,mode="cloud")["route"],"blocked")
    def test_cpu_route_still_requires_fresh_authorized_policy(self):
        provider={**GOOD,"allowed_gpus":["CPU"]}
        for patch in ({"dispatch_enabled":False},{"existing_cu_policy_verified":False},{"observed_at":NOW-301}):
            r=self.decision("build",provider={**provider,**patch},mode="cloud")
            self.assertEqual(r["route"],"blocked")
        self.assertEqual(self.decision("build",provider=provider,mode="cloud",sensitivity="private")["route"],"blocked")
    def test_general_task_does_not_silently_allocate_requested_gpu(self):
        r=self.decision("build",provider=GOOD,mode="cloud",gpu="H100")
        self.assertEqual(r["route"],"blocked")
        self.assertEqual(r["reason"],"cpu_workload_requested_gpu")
if __name__=="__main__": unittest.main()

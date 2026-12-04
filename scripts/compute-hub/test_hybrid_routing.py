import unittest
from cloud_router import Task, HostSample, decide

NOW = 1800000000
HOST = HostSample(NOW, 1.4, 1)
PROVIDER = {"state": "balance_verified", "observed_at": NOW,
            "balance_mcu": 1000000, "rate_mcu": 0, "active_assignments": 0,
            "dispatch_enabled": True, "admission_ready": True,
            "existing_cu_policy_verified": True, "policy_expires_at": NOW + 120,
            "unknown_jobs": 0, "reserved_mcu": 0, "allowed_gpus": ["CPU", "L4"]}


class HybridRoutingTests(unittest.TestCase):
    def route(self, kind, **kwargs):
        return decide(Task(kind=kind, mode="cloud", **kwargs), HOST, PROVIDER, NOW)

    def test_repeatable_work_keeps_script_engine(self):
        for kind in ("build", "test", "general", "data"):
            result = self.route(kind)
            self.assertEqual(result["execution_engine"], "script")
            self.assertEqual(result["approved_candidates"], ["CPU"])

    def test_exploratory_work_selects_agent_without_claiming_readiness(self):
        for kind in ("repair", "experiment"):
            result = self.route(kind)
            self.assertEqual(result["execution_engine"], "antigravity")
            self.assertEqual(result["prepare_command"], "agent")
            self.assertEqual(result["engine_readiness"], "not_checked")
            self.assertIn("runtime_native_auth", result["engine_prerequisites"])
            self.assertFalse(result["allocated"])
            self.assertTrue(result["requires_native_approval"])

    def test_engine_override_does_not_override_provider_gate(self):
        result = decide(Task("build", mode="cloud", execution="agent"), HOST, {}, NOW)
        self.assertEqual(result["execution_engine"], "antigravity")
        self.assertEqual(result["route"], "blocked")
        self.assertEqual(self.route("repair", execution="script")["execution_engine"], "script")

    def test_macos_requirement_is_not_migrated_by_load_or_engine(self):
        self.assertEqual(self.route("build", execution="agent", requires_macos=True)["route"], "blocked")
        self.assertEqual(decide(Task("repair", requires_macos=True), HOST, PROVIDER, NOW)["route"], "local")

    def test_sensitive_context_is_not_granted_by_agent_selection(self):
        self.assertEqual(self.route("repair", sensitivity="unknown")["route"], "blocked")
        self.assertEqual(self.route("repair", sensitivity="private")["route"], "blocked")

    def test_agent_does_not_claim_gpu_access_inside_cpu_only_sandbox(self):
        result = self.route("embedding", execution="agent")
        self.assertEqual(result["route"], "blocked")
        self.assertEqual(result["reason"], "agent_cloud_runtime_cpu_only")
        self.assertEqual(self.route("embedding", execution="script")["route"], "cloud_candidate")

    def test_invalid_engine_and_os_requirement_rejected(self):
        for kwargs in ({"execution": "unsafe"}, {"requires_macos": 1}):
            with self.assertRaises(ValueError):
                Task("general", **kwargs)


if __name__ == "__main__":
    unittest.main()

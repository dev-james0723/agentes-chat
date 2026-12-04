import subprocess
import unittest
from cloud_capabilities import local_capabilities


class CapabilityTests(unittest.TestCase):
    def test_local_version_help_are_not_remote_auth_evidence(self):
        calls = []
        def run(args):
            calls.append(args)
            if args[-1] == "version": return 0, "Version: 0.8.0\n"
            if args[-1] == "--version": return 0, "Antigravity CLI 1.5.24\n"
            return 0, "--output-format --print-timeout --mode --sandbox"
        report = local_capabilities(run, lambda _: "/opt/bin/agy", "/owner", now=1)
        self.assertTrue(report["colab"]["reviewed_version"])
        self.assertTrue(all(report["antigravity"]["flags"].values()))
        self.assertEqual(report["antigravity"]["authentication"], "not_checked")
        self.assertFalse(report["remote_agent"]["execution_verified"])
        self.assertFalse(report["transport"]["hosted_mcp_connected"])
        self.assertFalse(report["model_invoked"])
        self.assertTrue(all(a[-1] in ("version", "--version", "--help") for a in calls))

    def test_version_drift_is_not_reviewed(self):
        report = local_capabilities(lambda _: (0, "Version: 0.9.0"), lambda _: None)
        self.assertTrue(report["colab"]["available"])
        self.assertFalse(report["colab"]["reviewed_version"])

    def test_missing_cli_and_timed_out_probe_are_safe_results(self):
        def run(args): raise subprocess.TimeoutExpired(args, 5)
        report = local_capabilities(run, lambda _: "/opt/bin/agy")
        self.assertFalse(report["colab"]["available"])
        self.assertFalse(report["antigravity"]["available"])
        self.assertFalse(report["allocated"])

    def test_raw_error_urls_and_tokens_are_not_reflected(self):
        secret = "https://example.test/login?token=secret-value"
        report = local_capabilities(lambda _: (1, secret), lambda _: "/opt/bin/agy")
        self.assertNotIn(secret, str(report))
        self.assertIsNone(report["antigravity"]["version"])


if __name__ == "__main__":
    unittest.main()

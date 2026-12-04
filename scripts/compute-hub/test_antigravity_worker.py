"""Public fake-agy fixtures only; no live authentication or model generation."""
import hashlib
import json
import os
import signal
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import antigravity_worker as worker


FAKE_AGY = r'''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys, time
args = sys.argv[1:]
mode = pathlib.Path(__file__).with_name('fixture-mode').read_text().strip()
if args == ['--version']:
    print('Antigravity CLI 1.5.24', file=sys.stderr if mode == 'version-stderr' else sys.stdout)
elif args == ['--help']:
    print('-p --output-format --print-timeout --mode --sandbox')
elif '/usage' in args:
    if mode == 'auth':
        print('Authentication required: please sign in. fixture-secret-token')
        sys.exit(1)
    if mode in ['plain-help', 'quota-unavailable']:
        print('Usage: agy [options] [command]' if mode == 'plain-help' else 'Quota unavailable')
        sys.exit(0)
    quota = '0%' if mode == 'quota-zero' else '73%'
    print('Gemini Models\tWeekly Limit Remaining\t' + quota + '\t2026-12-09T13:30:45Z')
    print('Gemini Models\tFive Hour Limit Remaining\t' + quota + '\t2026-12-04T12:07:36Z')
else:
    assert '--sandbox' in args and '--dangerously-skip-permissions' not in args
    assert args[args.index('--mode') + 1] == 'auto'
    assert not any(k in os.environ for k in ['GEMINI_API_KEY', 'GOOGLE_API_KEY', 'OPENAI_API_KEY'])
    if mode == 'sleep':
        time.sleep(60)
    if mode == 'fork-sleep':
        child = subprocess.Popen(['sleep', '60'])
        pathlib.Path(__file__).with_name('child.pid').write_text(str(child.pid))
        time.sleep(60)
    if mode not in ['missing', 'error', 'malformed']:
        pathlib.Path('outputs/result.txt').write_text('wrong\n' if mode == 'wrong' else 'fixture-ok\n')
    if mode == 'malformed':
        print('not-json fixture-secret-token')
    else:
        print(json.dumps({'conversation_id':'fixture-conversation', 'status':'ERROR' if mode == 'error' else 'SUCCESS',
                          'response':'fixture-secret-token and private model text', 'duration_seconds':0.01,
                          'num_turns':1, 'usage':{'input_tokens':1,'output_tokens':1}}))
'''


class AntigravityWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.outputs = self.root / "outputs"
        self.outputs.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.agy = self.bin / "agy"
        self.agy.write_text(FAKE_AGY)
        self.agy.chmod(0o700)
        (self.bin / "fixture-mode").write_text("success")
        self.env = patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
                                           "OPENAI_API_KEY": "fixture-never-forward",
                                           "GEMINI_API_KEY": "fixture-never-forward"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.config = {"version": 1, "operation": "execute", "prompt": "fixture private prompt",
                       "model": None, "timeout_seconds": 60,
                       "context": [], "outputs": [{"name": "result.txt", "max_bytes": 64,
                           "sha256": hashlib.sha256(b"fixture-ok\n").hexdigest()}]}

    def write_config(self):
        (self.inputs / "jcc-agent.json").write_text(json.dumps(self.config))

    def run_fixture(self, mode="success", sandbox=True):
        (self.bin / "fixture-mode").write_text(mode)
        self.write_config()
        # Explicit fixture replacement, not evidence of real OS isolation.
        if sandbox:
            with patch.object(worker, "sandbox_prefix", return_value=[]), \
                    patch.object(worker, "verify_sandbox", return_value=True):
                code = worker.run_worker(self.inputs, self.outputs)
        else:
            with patch.object(worker, "sandbox_prefix", side_effect=worker.Blocked("sandbox_unavailable")):
                code = worker.run_worker(self.inputs, self.outputs)
        receipt = json.loads((self.outputs / "agent-receipt.json").read_text())
        return code, receipt

    def test_success_requires_json_and_matching_real_output(self):
        code, receipt = self.run_fixture()
        self.assertEqual(code, 0)
        self.assertEqual(receipt["state"], "success")
        self.assertTrue(receipt["agent_execution_verified"])
        self.assertEqual((self.outputs / "result.txt").read_bytes(), b"fixture-ok\n")
        raw = json.dumps(receipt)
        for private in ["fixture-secret-token", "fixture private prompt", "fixture-conversation", "fixture-never-forward"]:
            self.assertNotIn(private, raw)

    def test_exit_zero_alone_cannot_pass(self):
        for mode in ["missing", "wrong", "error", "malformed"]:
            with self.subTest(mode=mode):
                for file in self.outputs.iterdir():
                    file.unlink()
                code, receipt = self.run_fixture(mode)
                self.assertNotEqual(code, 0)
                self.assertFalse(receipt["agent_execution_verified"])
                self.assertFalse((self.outputs / "result.txt").exists())

    def test_auth_required_and_missing_sandbox_fail_closed(self):
        code, receipt = self.run_fixture("auth")
        self.assertNotEqual(code, 0)
        self.assertEqual(receipt["auth_state"], "auth_required")
        (self.outputs / "agent-receipt.json").unlink()
        code, receipt = self.run_fixture(sandbox=False)
        self.assertNotEqual(code, 0)
        self.assertEqual(receipt["reason"], "sandbox_unavailable")

    def test_probe_is_diagnostic_not_agent_execution(self):
        self.config.update(operation="probe", prompt="", outputs=[])
        code, receipt = self.run_fixture("auth")
        self.assertEqual(code, 0)
        self.assertEqual(receipt["state"], "success")
        self.assertEqual(receipt["auth_state"], "auth_required")
        self.assertFalse(receipt["agent_execution_verified"])
        self.assertFalse(receipt["generation_invoked"])

    def test_probe_reports_missing_cli_and_sandbox_without_false_execution(self):
        self.config.update(operation="probe", prompt="", outputs=[])
        self.agy.unlink()
        # Never fall through to a real agy installed later on the host PATH.
        with patch.object(worker.shutil, "which", return_value=None):
            code, receipt = self.run_fixture(sandbox=False)
        self.assertEqual(code, 0)
        self.assertTrue(receipt["probe_completed"])
        self.assertFalse(receipt["agent_execution_verified"])
        self.assertFalse(receipt["generation_invoked"])
        self.assertEqual(set(receipt["missing_prerequisites"]), {"sandbox_unavailable", "agy_not_installed"})

    def test_plain_help_and_quota_error_do_not_prove_auth_readiness(self):
        for mode in ["plain-help", "quota-unavailable"]:
            with self.subTest(mode=mode):
                for file in self.outputs.iterdir():
                    file.unlink()
                code, receipt = self.run_fixture(mode)
                self.assertNotEqual(code, 0)
                self.assertEqual(receipt["auth_state"], "unknown")
                self.assertFalse(receipt["generation_invoked"])
                self.assertFalse(receipt["agent_execution_verified"])

    def test_zero_quota_is_authenticated_but_blocks_generation(self):
        code, receipt = self.run_fixture("quota-zero")
        self.assertNotEqual(code, 0)
        self.assertEqual(receipt["auth_state"], "available")
        self.assertEqual(receipt["quota_state"], "exhausted")
        self.assertEqual(receipt["reason"], "native_cloud_quota_unavailable")
        self.assertFalse(receipt["generation_invoked"])

    def test_observed_quota_parser_rejects_unknown_malformed_or_error_reports(self):
        good = ("Gemini Models\tWeekly Limit Remaining\t73%\t2026-12-09T13:30:45Z\n"
                "Gemini Models\tFive Hour Limit Remaining\t96%\t2026-12-04T12:07:36Z\n")
        parsed = worker.usage_state(worker.CommandResult(0, good.encode(), b""))
        self.assertEqual(parsed["available_model_categories"], ["Gemini Models"])
        for text in [good.splitlines()[0], good.replace("73%", "101%"),
                     good.replace("2026-12-09", "2026-99-09"), good + "Quota unavailable\n",
                     good + "Usage: agy [options]\n", good + good, "Usage: fixture quota available"]:
            with self.subTest(text=text):
                self.assertEqual(worker.usage_state(worker.CommandResult(0, text.encode(), b""))["auth_state"], "unknown")

    def test_version_stderr_is_supported_and_sandbox_is_checked_in_probe(self):
        self.config.update(operation="probe", prompt="", outputs=[])
        code, receipt = self.run_fixture("version-stderr", sandbox=False)
        self.assertEqual(code, 0)
        self.assertEqual(receipt["agy_version"], "1.5.24")
        self.assertFalse(receipt["sandbox"]["verified"])
        self.assertIn("sandbox_unavailable", receipt["missing_prerequisites"])

    def test_probe_timeout_does_not_pass_as_completed_diagnostic(self):
        self.config.update(operation="probe", prompt="", outputs=[])
        self.write_config()
        with patch.object(worker, "sandbox_prefix", return_value=[]), \
                patch.object(worker, "verify_sandbox", side_effect=worker.Blocked("sandbox_probe_timeout")):
            code = worker.run_worker(self.inputs, self.outputs)
        receipt = json.loads((self.outputs / "agent-receipt.json").read_text())
        self.assertNotEqual(code, 0)
        self.assertTrue(receipt["timed_out"])
        self.assertFalse(receipt["probe_completed"])

    def test_only_inner_usage_probe_timeout_returns_downloadable_incomplete_diagnostic(self):
        original = worker.bounded_run
        def usage_timeout(argv, **kwargs):
            if "/usage" in argv:
                return worker.CommandResult(-9, b"fixture-private-stdout", b"fixture-private-stderr", timed_out=True)
            return original(argv, **kwargs)
        for operation in ["probe", "execute"]:
            with self.subTest(operation=operation):
                for file in self.outputs.iterdir():
                    file.unlink()
                if operation == "probe":
                    execute_config = self.config.copy()
                    self.config.update(operation="probe", prompt="", outputs=[])
                else:
                    self.config = execute_config
                with patch.object(worker, "bounded_run", side_effect=usage_timeout):
                    code, receipt = self.run_fixture(sandbox=False)
                self.assertEqual(code == 0, operation == "probe")
                self.assertTrue(receipt["timed_out"])
                self.assertFalse(receipt["generation_invoked"])
                self.assertFalse(receipt["agent_execution_verified"])
                self.assertFalse(receipt["probe_completed"])
                self.assertEqual(receipt["auth_state"], "unknown")
                self.assertEqual(receipt["quota_state"], "unknown")
                self.assertNotIn("fixture-private-", json.dumps(receipt))
                if operation == "probe":
                    self.assertEqual(receipt["state"], "diagnostic_incomplete")
                    self.assertEqual(receipt["reason"], "usage_probe_timeout")
                    self.assertEqual(receipt["agy_version"], "1.5.24")
                    self.assertIn("--print-timeout", receipt["supported_flags"])
                    self.assertEqual(set(receipt["missing_prerequisites"]), {"sandbox_unavailable", "native_cloud_auth_unverified"})

    def test_invalid_output_directory_cannot_receive_receipt_through_symlink(self):
        self.write_config()
        linked = self.root / "linked-output"
        linked.symlink_to(self.outputs)
        self.assertNotEqual(worker.run_worker(self.inputs, linked), 0)
        self.assertEqual(list(self.outputs.iterdir()), [])

    def test_tampered_context_is_rejected_before_agent_invocation(self):
        (self.inputs / "context-000.dat").write_bytes(b"tampered")
        self.config["context"] = [{"name": "context-000.dat", "target": "AGENTS.md", "bytes": 4,
                                    "sha256": hashlib.sha256(b"safe").hexdigest()}]
        code, receipt = self.run_fixture()
        self.assertNotEqual(code, 0)
        self.assertEqual(receipt["reason"], "context_integrity_failed")
        self.assertFalse(receipt["generation_invoked"])

    def test_output_symlink_is_never_published(self):
        def malicious_run(argv, **kwargs):
            if "-p" in argv and "/usage" not in argv:
                (Path(kwargs["cwd"]) / "outputs/result.txt").symlink_to(self.agy)
                return worker.CommandResult(0, json.dumps({"conversation_id":"fixture", "status":"SUCCESS",
                    "response":"", "duration_seconds":1, "num_turns":1, "usage":{}}).encode(), b"")
            return original(argv, **kwargs)
        original = worker.bounded_run
        with patch.object(worker, "bounded_run", side_effect=malicious_run):
            code, receipt = self.run_fixture()
        self.assertNotEqual(code, 0)
        self.assertFalse((self.outputs / "result.txt").exists())

    def test_bounded_run_limits_output_and_cleans_process_group_on_timeout(self):
        import sys
        noisy = worker.bounded_run([sys.executable, "-c", "import sys;sys.stdout.write('x'*100000)"],
                                   cwd=self.root, env=worker.clean_env(), timeout=3, max_bytes=1024)
        self.assertTrue(noisy.output_limited)
        self.assertLessEqual(len(noisy.stdout) + len(noisy.stderr), 1024)
        pid_file = self.root / "child.pid"
        script = "import subprocess,time,pathlib; p=subprocess.Popen(['sleep','60']); pathlib.Path(%r).write_text(str(p.pid));time.sleep(60)" % str(pid_file)
        result = worker.bounded_run([sys.executable, "-c", script], cwd=self.root,
                                    env=worker.clean_env(), timeout=0.5)
        self.assertTrue(result.timed_out)
        pid = int(pid_file.read_text())
        # A killed descendant can remain a zombie until its adopting init reaps it.
        state = Path('/proc') / str(pid) / 'stat'
        self.assertTrue(not state.exists() or state.read_text().split()[2] == 'Z')

    def test_clean_env_drops_api_billing_credentials(self):
        with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": "/fixture/key.json",
                                     "GOOGLE_CLOUD_PROJECT": "fixture", "GOOGLE_API_KEY": "fixture"}):
            env = worker.clean_env()
        for key in ["OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT"]:
            self.assertNotIn(key, env)

    def test_sigterm_worker_cleans_active_agent_process_group(self):
        import subprocess
        import sys
        (self.bin / "fixture-mode").write_text("fork-sleep")
        self.write_config()
        script = """import sys
sys.path.insert(0, sys.argv[1])
import antigravity_worker as worker
worker.sandbox_prefix=lambda *args: []
worker.verify_sandbox=lambda *args: True
raise SystemExit(worker.run_worker(sys.argv[2],sys.argv[3]))
"""
        process = subprocess.Popen([sys.executable, "-c", script, str(Path(worker.__file__).parent),
                                    str(self.inputs), str(self.outputs)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        child_file = self.bin / "child.pid"
        deadline = time.monotonic() + 4
        while not child_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(child_file.exists(), "fake agent reached the bounded execution phase")
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=4), 143)
        receipt = json.loads((self.outputs / "agent-receipt.json").read_text())
        self.assertEqual(receipt["reason"], "worker_interrupted")
        self.assertFalse(receipt["agent_execution_verified"])
        pid = int(child_file.read_text())
        status = Path("/proc") / str(pid) / "stat"
        self.assertTrue(not status.exists() or status.read_text().split()[2] == "Z")


if __name__ == "__main__":
    unittest.main()

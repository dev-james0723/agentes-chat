"""Read-only, bounded local capability report; no login, model, or allocation."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import time


MCP_ENDPOINT = "https://colaboratory.googleapis.com/mcp"
COLAB_VERSION = "Version: 0.8.0"
AGY_FLAGS = ("--output-format", "--print-timeout", "--mode", "--sandbox")


def _read(argv, timeout=5):
    # A help/version diagnostic must not inherit API keys or API billing settings.
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR")
           if k in os.environ}
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, timeout=timeout,
                            cwd="/", env=env, check=False)
    if len(result.stdout) + len(result.stderr) > 262144:
        raise ValueError("oversized capability response")
    return result.returncode, result.stdout + "\n" + result.stderr


def local_capabilities(run=_read, which=shutil.which, home=None, now=None):
    """Only report observed local binaries. Remote/auth readiness stays unknown."""
    root = Path.home() if home is None else Path(home)
    colab = {"available": False, "reviewed_version": False, "version": None}
    agent = {"available": False, "version": None, "flags": {},
             "authentication": "not_checked", "sandbox": "not_checked"}
    try:
        rc, text = run([str(root / ".local/bin/colab"), "version"])
        version = text.strip()
        colab.update(available=rc == 0,
                     reviewed_version=rc == 0 and version == COLAB_VERSION,
                     version=version if re.fullmatch(r"Version: [0-9]+(?:\.[0-9]+){2}", version) else None)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        colab["error"] = "local_cli_unavailable_or_unverified"
    executable = which("agy")
    if executable:
        try:
            rc, version_text = run([executable, "--version"])
            versions = re.findall(r"(?<![\w.])\d+\.\d+\.\d+(?![\w.])", version_text)
            version = versions[0] if len(versions) == 1 else None
            help_rc, help_text = run([executable, "--help"])
            agent.update(available=rc == 0 and version is not None, version=version,
                         flags={flag: help_rc == 0 and re.search(
                             re.escape(flag) + r"(?![\w-])", help_text) is not None
                             for flag in AGY_FLAGS})
        except (OSError, ValueError, subprocess.TimeoutExpired):
            agent["error"] = "local_agent_unavailable_or_unverified"
    return {"schema": 1, "observed_at": int(time.time()) if now is None else now,
            "release": "2.0", "scope": "local_only", "read_only": True,
            "allocated": False, "model_invoked": False, "colab": colab,
            "antigravity": agent,
            "remote_agent": {"state": "not_checked", "execution_verified": False,
                             "supported_runtimes": ["CPU"],
                             "next_step": "prepare_public_agent_probe_recipe"},
            "transport": {"active": "reviewed_colab_cli", "ledger": "existing_ac_compute_hub",
                          "hosted_mcp_endpoint": MCP_ENDPOINT,
                          "hosted_mcp_connected": False,
                          "hosted_mcp_execution_enabled": False}}

"""Standalone bounded Antigravity recipe worker. No dispatch or policy authority.

The probe is diagnostic: /usage does not generate a model response. Execution
requires native cloud authentication, real bubblewrap write isolation, a JSON
SUCCESS result, and every declared artifact. The agy --sandbox flag alone is
never accepted as evidence of isolation. No local credentials are transferred.
"""
import errno
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime

CONFIG_NAME = "jcc-agent.json"
RECEIPT_NAME = "agent-receipt.json"
RECEIPT_LIMIT = 16384
CONTEXT_FILE_LIMIT = 4 * 1024 * 1024
CONTEXT_TOTAL_LIMIT = 16 * 1024 * 1024
OUTPUT_TOTAL_LIMIT = 100 * 1024 * 1024 - RECEIPT_LIMIT
COMMAND_OUTPUT_LIMIT = 256 * 1024
RESERVED_NAMES = {CONFIG_NAME, RECEIPT_NAME, "job.py", "manifest.json"}
TERMINAL_STATUSES = {"SUCCESS", "ERROR", "CANCELED", "INTERRUPTED", "INVALID", "WAITING", "RUNNING"}
ARCHIVE_SUFFIXES = {".zip", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".7z", ".rar", ".zst"}


class Blocked(ValueError):
    """A fixed, non-sensitive reason code suitable for a receipt."""


class Interrupted(Exception):
    pass


@dataclass
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    output_limited: bool = False


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def flat_name(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value) is not None


def secret_part(part):
    name = part.casefold()
    return (name in {".git", ".ssh", ".gnupg", ".aws", ".kube", ".config", ".docker",
                     ".npmrc", ".pypirc", ".netrc", ".bash_history", ".zsh_history",
                     "id_rsa", "id_ed25519", "auth.json",
                     "application_default_credentials.json", "oauth.json"}
            or name == ".env" or name.startswith(".env.")
            or re.search(r"(^|[-_.])(secrets?|credentials?|tokens?|keychains?)([-_.]|$)", name) is not None
            or Path(name).suffix in {".pem", ".key", ".p12", ".pfx", ".keychain", ".keychain-db"})


def safe_target(value):
    if not isinstance(value, str) or not value or len(value) > 240 or "\\" in value:
        return False
    parts = value.split("/")
    if any(not p or p in (".", "..") or len(p) > 96 for p in parts):
        return False
    if any(secret_part(p) for p in parts) or parts[0].casefold() in RESERVED_NAMES | {"outputs", ".jcc"}:
        return False
    for i, part in enumerate(parts):
        if part == ".agents" and i == 0 and len(parts) >= 4 and parts[1] == "skills":
            continue
        if not flat_name(part) or part.startswith("."):
            return False
    return PurePosixPath(value).as_posix() == value


def archive_bytes(raw):
    return (raw.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\x1f\x8b", b"BZh",
                            b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c", b"Rar!", b"\x28\xb5\x2f\xfd"))
            or len(raw) > 262 and raw[257:262] == b"ustar")


def bounded_file(path, limit):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise Blocked("noncanonical_file")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fp:
            before = os.fstat(fp.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
                raise Blocked("file_contract_failed")
            raw = fp.read(limit + 1)
            after = os.fstat(fp.fileno())
            if len(raw) > limit or (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise Blocked("file_contract_failed")
            return raw
    except OSError as exc:
        raise Blocked("file_contract_failed") from exc


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise Blocked("duplicate_json_key")
        obj[key] = value
    return obj


def validate_config(config):
    fields = {"version", "operation", "prompt", "context", "outputs", "timeout_seconds", "model"}
    if (not isinstance(config, dict) or set(config) != fields or type(config["version"]) is not int
            or config["version"] != 1 or config["operation"] not in ("probe", "execute")
            or not isinstance(config["prompt"], str) or len(config["prompt"].encode()) > 8192
            or type(config["timeout_seconds"]) is not int or not 1 <= config["timeout_seconds"] <= 570
            or config["model"] is not None and (not isinstance(config["model"], str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,95}", config["model"]) is None)):
        raise Blocked("invalid_agent_contract")
    context, outputs = config["context"], config["outputs"]
    if (not isinstance(context, list) or len(context) > 15
            or not isinstance(outputs, list) or len(outputs) > 15):
        raise Blocked("invalid_agent_contract")
    seen_names, seen_targets, total = set(), [], 0
    for item in context:
        if (not isinstance(item, dict) or set(item) != {"name", "target", "bytes", "sha256"}
                or not isinstance(item["name"], str) or re.fullmatch(r"context-[0-9]{3}\.dat", item["name"]) is None
                or item["name"] in seen_names or not safe_target(item["target"])
                or Path(item["target"]).suffix.casefold() in ARCHIVE_SUFFIXES
                or type(item["bytes"]) is not int or not 0 <= item["bytes"] <= CONTEXT_FILE_LIMIT
                or not valid_digest(item["sha256"])):
            raise Blocked("invalid_context_contract")
        target = item["target"].casefold()
        if any(target == old or target.startswith(old + "/") or old.startswith(target + "/") for old in seen_targets):
            raise Blocked("conflicting_context_targets")
        seen_names.add(item["name"])
        seen_targets.append(target)
        total += item["bytes"]
    if total > CONTEXT_TOTAL_LIMIT:
        raise Blocked("context_budget_exceeded")
    seen_names, total = set(), 0
    for item in outputs:
        if (not isinstance(item, dict) or set(item) not in ({"name", "max_bytes"}, {"name", "max_bytes", "sha256"})
                or not flat_name(item["name"]) or item["name"].casefold() in RESERVED_NAMES
                or item["name"].casefold() in seen_names or secret_part(item["name"])
                or type(item["max_bytes"]) is not int or not 0 < item["max_bytes"] <= OUTPUT_TOTAL_LIMIT
                or "sha256" in item and not valid_digest(item["sha256"])):
            raise Blocked("invalid_output_contract")
        seen_names.add(item["name"].casefold())
        total += item["max_bytes"]
    if total > OUTPUT_TOTAL_LIMIT:
        raise Blocked("output_budget_exceeded")
    if config["operation"] == "probe":
        if config["prompt"] or context or outputs or config["model"] is not None:
            raise Blocked("probe_must_be_diagnostic_only")
    elif not config["prompt"].strip() or not outputs:
        raise Blocked("execution_requires_prompt_and_outputs")
    return config


def clean_env():
    # Native cloud HOME is used in place. API keys, ADC/project billing variables,
    # proxy credentials, Python injection paths, and local secrets are not passed.
    allowed = ("PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["CI"] = "1"
    env["NO_COLOR"] = "1"
    return env


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=0.15)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def bounded_run(argv, *, cwd, env, timeout, max_bytes=COMMAND_OUTPUT_LIMIT):
    """Drain bounded pipes; terminate the entire process group on any exit path."""
    if timeout <= 0:
        return CommandResult(-1, b"", b"", timed_out=True)
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    selector = selectors.DefaultSelector()
    chunks = {"stdout": bytearray(), "stderr": bytearray()}
    timed_out = limited = False
    deadline = time.monotonic() + timeout
    try:
        for name in chunks:
            stream = getattr(process, name)
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        while selector.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            for key, _ in selector.select(min(left, 0.2)):
                raw = os.read(key.fileobj.fileno(), 8192)
                if not raw:
                    selector.unregister(key.fileobj)
                    continue
                remaining = max_bytes - sum(len(x) for x in chunks.values())
                chunks[key.data].extend(raw[:remaining])
                if len(raw) > remaining:
                    limited = True
                    break
            if limited:
                break
        if not timed_out and not limited:
            try:
                process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        kill_group(process)
        selector.close()
        process.stdout.close()
        process.stderr.close()
    return CommandResult(process.returncode, bytes(chunks["stdout"]), bytes(chunks["stderr"]), timed_out, limited)


def check_command(result, receipt):
    receipt["timed_out"] |= result.timed_out
    receipt["output_limited"] |= result.output_limited
    if result.timed_out:
        raise Blocked("command_timeout")
    if result.output_limited:
        raise Blocked("command_output_limit")


def sandbox_prefix(workspace, context):
    bwrap = shutil.which("bwrap")
    if sys.platform != "linux" or not bwrap:
        raise Blocked("sandbox_unavailable")
    prefix = [bwrap, "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
              "--unshare-uts", "--unshare-ipc", "--cap-drop", "ALL", "--ro-bind", "/", "/",
              "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
              "--bind", str(workspace), str(workspace), "--chdir", str(workspace)]
    # Read-only bind mounts prevent chmod/overwrite even when the runtime UID is root.
    for target in [workspace / ".jcc/immutable", *[workspace / item["target"] for item in context]]:
        prefix.extend(["--ro-bind", str(target), str(target)])
    return prefix + ["--"]


def verify_sandbox(prefix, workspace, env, timeout):
    """Verify an actual new mount namespace and denied writes in that wrapper."""
    try:
        host_ns = os.readlink("/proc/self/ns/mnt")
    except OSError:
        return False
    code = """import errno,os,pathlib,sys
if os.readlink('/proc/self/ns/mnt') == sys.argv[1]: sys.exit(3)
for p in ['/etc/passwd', str(pathlib.Path.cwd()/'.jcc/immutable')]:
    try:
        fd=os.open(p,os.O_WRONLY); os.close(fd); sys.exit(4)
    except OSError as e:
        if e.errno not in (errno.EROFS,errno.EPERM,errno.EACCES): sys.exit(5)
p=pathlib.Path('.jcc/write-probe');p.write_bytes(b'probe');p.unlink()
print('JCC_SANDBOX_OK')
"""
    result = bounded_run(prefix + [sys.executable, "-c", code, host_ns], cwd=workspace,
                         env=env, timeout=timeout, max_bytes=8192)
    if result.timed_out:
        raise Blocked("sandbox_probe_timeout")
    if result.output_limited:
        raise Blocked("sandbox_probe_output_limit")
    return (result.returncode == 0 and not result.timed_out and not result.output_limited
            and result.stdout.strip() == b"JCC_SANDBOX_OK")


def inspect_success(raw):
    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, UnicodeDecodeError) as exc:
        raise Blocked("invalid_agent_json") from exc
    if not isinstance(value, dict) or value.get("status") not in TERMINAL_STATUSES:
        raise Blocked("invalid_agent_json")
    if value["status"] != "SUCCESS":
        raise Blocked("agent_status_not_success")
    duration = value.get("duration_seconds")
    if (not isinstance(value.get("conversation_id"), str) or not value["conversation_id"]
            or not isinstance(value.get("response"), str) or type(duration) not in (int, float)
            or not math.isfinite(duration) or duration < 0
            or type(value.get("num_turns")) is not int or value["num_turns"] < 1
            or not isinstance(value.get("usage"), dict)):
        raise Blocked("invalid_agent_success_schema")
    return {"agent_status": "SUCCESS", "duration_seconds": duration, "num_turns": value["num_turns"]}


def usage_state(result):
    """Recognize the observed agy 1.5.24 TSV shape; unknown layouts fail closed.

    Official docs promise a text report, not this exact grammar. Local observed
    fixtures only define the parser; each runtime must provide its own report.
    Authentication and positive remaining quota are different conditions.
    """
    state = {"auth_state": "unknown", "quota_state": "unknown", "available_model_categories": []}
    text = (result.stdout + b"\n" + result.stderr).decode(errors="replace")
    if re.search(r"\bauth(?:entication)?[ _-]required\b|\bnot authenticated\b|\bnot logged in\b|\bunauthenticated\b|\bsign[ -]?in\b|\blog[ -]?in\b", text, re.I):
        state["auth_state"] = "auth_required"
        return state
    if (result.returncode != 0 or result.timed_out or result.output_limited
            or re.search(r"\b(?:error|failed|failure|unavailable|unauthorized|forbidden)\b|^\s*(?:usage|options|commands|help)\s*:", text, re.I | re.M)):
        return state
    categories = {"Gemini Models", "Claude Models", "GPT Models", "Claude and GPT Models"}
    labels = {"Weekly Limit Remaining", "Five Hour Limit Remaining"}
    groups = {}
    for line in text.splitlines():
        row = [field.strip() for field in line.split("\t")]
        if not row or row[0] not in categories:
            continue
        if len(row) != 4 or row[1] not in labels:
            continue
        if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?%", row[2]):
            return state
        value = float(row[2][:-1])
        if not 0 <= value <= 100 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", row[3]):
            return state
        try:
            reset = datetime.fromisoformat(row[3].replace("Z", "+00:00"))
            if reset.tzinfo is None:
                return state
        except ValueError:
            return state
        limits = groups.setdefault(row[0], {})
        if row[1] in limits:
            return state
        limits[row[1]] = value
    complete = {name: limits for name, limits in groups.items() if set(limits) == labels}
    if complete:
        available = sorted(name for name, limits in complete.items() if all(value > 0 for value in limits.values()))
        state.update(auth_state="available", quota_state="available" if available else "exhausted",
                     available_model_categories=available)
    return state


def write_private(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fp:
        fp.write(raw)
        fp.flush()
        os.fsync(fp.fileno())


def publish_outputs(workspace, output_dir, contract):
    verified = []
    for item in contract:
        path = workspace / "outputs" / item["name"]
        try:
            raw = bounded_file(path, item["max_bytes"])
        except Blocked as exc:
            raise Blocked("output_contract_failed") from exc
        sha = digest(raw)
        if "sha256" in item and sha != item["sha256"]:
            raise Blocked("output_checksum_failed")
        verified.append((item["name"], raw, sha))
    written = []
    try:
        for name, raw, _ in verified:
            target = output_dir / name
            write_private(target, raw)
            written.append(target)
    except BaseException:
        for target in written:
            target.unlink(missing_ok=True)
        raise
    return [{"name": name, "bytes": len(raw), "sha256": sha} for name, raw, sha in verified]


def run_worker(input_dir, output_dir):
    receipt = {"version": 1, "state": "blocked", "reason": "not_started", "operation": None,
               "probe_completed": False, "agent_execution_verified": False, "generation_invoked": False,
               "auth_state": "unknown", "quota_state": "unknown", "available_model_categories": [],
               "agy_version": None, "agent_status": None,
               "sandbox": {"method": "bubblewrap_outer", "verified": False},
               "context": [], "outputs": [], "timeout_seconds": None,
               "timed_out": False, "output_limited": False, "supported_flags": [],
               "missing_prerequisites": []}
    code = 2
    output_safe = False
    previous_handlers = {}
    def interrupted(signum, _frame):
        raise Interrupted(str(signum))
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[sig] = signal.signal(sig, interrupted)
        input_dir, output_dir = Path(input_dir), Path(output_dir)
        if (not output_dir.is_absolute() or output_dir.resolve() != output_dir
                or not output_dir.is_dir() or any(output_dir.iterdir())):
            raise Blocked("invalid_input_output_directory")
        output_safe = True
        if not input_dir.is_absolute() or input_dir.resolve() != input_dir or not input_dir.is_dir():
            raise Blocked("invalid_input_output_directory")
        config = validate_config(json.loads(bounded_file(input_dir / CONFIG_NAME, 32768), object_pairs_hook=unique_object))
        receipt.update(operation=config["operation"], timeout_seconds=config["timeout_seconds"])
        deadline = time.monotonic() + config["timeout_seconds"]
        def left(cap=600):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                receipt["timed_out"] = True
                raise Blocked("worker_timeout")
            return min(cap, remaining)
        with tempfile.TemporaryDirectory(prefix="jcc-agent-") as temporary:
            workspace = Path(temporary).resolve()
            (workspace / "outputs").mkdir(mode=0o700)
            (workspace / ".jcc").mkdir(mode=0o700)
            (workspace / ".jcc/immutable").write_bytes(b"immutable-sandbox-canary")
            for item in config["context"]:
                try:
                    raw = bounded_file(input_dir / item["name"], CONTEXT_FILE_LIMIT)
                except Blocked as exc:
                    raise Blocked("context_integrity_failed") from exc
                if len(raw) != item["bytes"] or digest(raw) != item["sha256"] or archive_bytes(raw):
                    raise Blocked("context_integrity_failed")
                target = workspace / item["target"]
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_private(target, raw)
                target.chmod(0o400)
                receipt["context"].append({"target": item["target"], "bytes": len(raw), "sha256": item["sha256"]})
            env = clean_env()
            if config["operation"] == "probe":
                try:
                    prefix = sandbox_prefix(workspace, config["context"])
                    if not verify_sandbox(prefix, workspace, env, left(8)):
                        raise Blocked("sandbox_isolation_unverified")
                    receipt["sandbox"]["verified"] = True
                except Blocked as exc:
                    if str(exc) not in {"sandbox_unavailable", "sandbox_isolation_unverified"}:
                        raise
                    receipt["sandbox"]["reason"] = str(exc)
                    receipt["missing_prerequisites"].append(str(exc))
            agy = shutil.which("agy", path=env["PATH"])
            if not agy:
                raise Blocked("agy_not_installed")
            version = bounded_run([agy, "--version"], cwd=workspace, env=env, timeout=left(8), max_bytes=8192)
            check_command(version, receipt)
            match = re.search(rb"\b[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.]+)?\b", version.stdout + version.stderr)
            if version.returncode != 0 or not match:
                raise Blocked("agy_version_unavailable")
            receipt["agy_version"] = match.group().decode("ascii")
            help_result = bounded_run([agy, "--help"], cwd=workspace, env=env, timeout=left(8), max_bytes=32768)
            check_command(help_result, receipt)
            help_text = (help_result.stdout + help_result.stderr).decode(errors="replace")
            flags = ["-p", "--print-timeout", "--output-format", "--mode", "--sandbox", "--model"]
            receipt["supported_flags"] = [flag for flag in flags if re.search(r"(?<![\w-])" + re.escape(flag) + r"(?=[\s=,<\[]|$)", help_text)]
            required = ["-p", "--print-timeout"]
            if config["operation"] == "execute":
                required += ["--output-format", "--mode", "--sandbox"]
                if config["model"] is not None:
                    required.append("--model")
            if help_result.returncode != 0 or any(flag not in receipt["supported_flags"] for flag in required):
                raise Blocked("agy_required_flags_unavailable")
            if config["operation"] == "probe" and any(flag not in receipt["supported_flags"] for flag in flags[:5]):
                receipt["missing_prerequisites"].append("agy_execution_flags_unavailable")
            usage_timeout = left(25)
            usage = bounded_run([agy, "-p", "/usage", "--print-timeout", "20s"],
                                cwd=workspace, env=env, timeout=usage_timeout, max_bytes=32768)
            # Only the inner diagnostic command's own time budget may produce
            # a downloadable partial result. A spent worker deadline, size-limit
            # violation, or failed execute remains a failed reviewed recipe.
            if (config["operation"] == "probe" and usage.timed_out and not usage.output_limited
                    and usage_timeout == 25 and time.monotonic() < deadline):
                raise Blocked("usage_probe_timeout")
            check_command(usage, receipt)
            receipt.update(usage_state(usage))
            receipt["probe_completed"] = True
            if config["operation"] == "probe":
                if receipt["auth_state"] != "available":
                    receipt["missing_prerequisites"].append("native_cloud_auth_required" if receipt["auth_state"] == "auth_required" else "native_cloud_auth_unverified")
                elif receipt["quota_state"] != "available":
                    receipt["missing_prerequisites"].append("native_cloud_quota_unavailable")
                receipt.update(state="success", reason="diagnostic_only")
                code = 0
            else:
                if receipt["auth_state"] != "available":
                    raise Blocked("native_cloud_auth_required" if receipt["auth_state"] == "auth_required" else "native_cloud_auth_unverified")
                if receipt["quota_state"] != "available":
                    raise Blocked("native_cloud_quota_unavailable")
                if config["model"] is not None:
                    family = config["model"].lower()
                    eligible = receipt["available_model_categories"]
                    if (family.startswith("gemini") and "Gemini Models" not in eligible
                            or family.startswith("claude") and not any(x in eligible for x in ("Claude Models", "Claude and GPT Models"))
                            or family.startswith("gpt") and not any(x in eligible for x in ("GPT Models", "Claude and GPT Models"))):
                        raise Blocked("selected_model_quota_unavailable")
                prefix = sandbox_prefix(workspace, config["context"])
                if not verify_sandbox(prefix, workspace, env, left(8)):
                    raise Blocked("sandbox_isolation_unverified")
                receipt["sandbox"]["verified"] = True
                print_seconds = max(1, int(left()) - 3)
                output_rules = "\n".join("- outputs/" + item["name"] + " (maximum " + str(item["max_bytes"]) + " bytes)" for item in config["outputs"])
                prompt = (config["prompt"] + "\n\nJob artifact contract: create each of these files in the current workspace. "
                          "Input files are immutable: copy their contents into new working files when edits are required, "
                          "then put deliverables in outputs/. Do not request credentials or use API-key billing.\n" + output_rules)
                argv = prefix + [agy, "-p", prompt, "--output-format", "json", "--print-timeout",
                                 str(print_seconds) + "s", "--mode", "auto", "--sandbox"]
                if config["model"] is not None:
                    argv += ["--model", config["model"]]
                receipt["generation_invoked"] = True
                execution = bounded_run(argv, cwd=workspace, env=env, timeout=left())
                check_command(execution, receipt)
                if execution.returncode != 0:
                    raise Blocked("agent_process_failed")
                receipt.update(inspect_success(execution.stdout))
                for item in config["context"]:
                    if digest(bounded_file(workspace / item["target"], item["bytes"])) != item["sha256"]:
                        raise Blocked("context_changed")
                receipt["outputs"] = publish_outputs(workspace, output_dir, config["outputs"])
                receipt.update(state="success", reason="verified_outputs", agent_execution_verified=True)
                code = 0
    except Interrupted:
        receipt.update(state="failed", reason="worker_interrupted", agent_execution_verified=False)
        code = 143
    except Blocked as exc:
        receipt.update(state="blocked", reason=str(exc), agent_execution_verified=False)
        if "timeout" in str(exc):
            receipt["timed_out"] = True
        if "output_limit" in str(exc):
            receipt["output_limited"] = True
        if receipt["operation"] == "probe" and str(exc) == "usage_probe_timeout":
            receipt["missing_prerequisites"].append("native_cloud_auth_unverified")
            receipt.update(state="diagnostic_incomplete", probe_completed=False)
            code = 0
        elif receipt["operation"] == "probe" and str(exc) in {"agy_not_installed", "agy_version_unavailable", "agy_required_flags_unavailable"}:
            receipt["missing_prerequisites"].append(str(exc))
            receipt.update(state="success", reason="diagnostic_only", probe_completed=True)
            code = 0
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        receipt.update(state="failed", reason="worker_contract_or_runtime_error", agent_execution_verified=False)
        code = 1
    finally:
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)
    try:
        if not output_safe:
            return code
        raw = json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > RECEIPT_LIMIT:
            return 1
        write_private(Path(output_dir) / RECEIPT_NAME, raw)
    except (OSError, ValueError, TypeError):
        return 1
    return code


def main():
    input_dir, output_dir = os.environ.get("JCC_INPUT_DIR"), os.environ.get("JCC_OUTPUT_DIR")
    if not input_dir or not output_dir:
        return 2
    return run_worker(input_dir, output_dir)


if __name__ == "__main__":
    raise SystemExit(main())

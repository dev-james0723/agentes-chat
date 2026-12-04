"""Update the managed skill/observer atomically; never activate compute dispatch.

The old release is retained. A journal restores only verified installer-owned
paths after process interruption. This is not a power-loss durability guarantee.
The caller separately reloads the observer.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import stat
import sys
import tempfile


SOURCES = {
    "SKILL.md": "skills/james-cloud-compute/SKILL.md",
    **{"scripts/" + name: name for name in (
        "cloud_router.py", "compute_hub.py", "gpu_smoke.py", "owner_setup.py",
        "benchmark_recipe.py", "recipe_prepare.py", "cpu_build_canary.py",
        "cloud_capabilities.py", "agent_recipe.py", "antigravity_worker.py",
    )},
}
V1_1_FILES = set(SOURCES) - {"scripts/cloud_capabilities.py", "scripts/agent_recipe.py",
                           "scripts/antigravity_worker.py"}
LEGACY_FILES = {"SKILL.md", "scripts/cloud_router.py", "scripts/compute_hub.py",
                "scripts/gpu_smoke.py"}
# The first deployed observer predates the packaged smoke helper. Its directory
# must still match the digest of these exact three files; omission from a later
# four-file release cannot pass that same identity check.
LEGACY_OBSERVER_FILES = LEGACY_FILES - {"scripts/gpu_smoke.py"}
SKILL_ROOTS = (".agents/skills", ".codex/skills", ".claude/skills",
               ".cursor/skills", ".gemini/config/skills")
MANIFEST = "release.json"
MAX_FILE_BYTES = 2 * 1024 * 1024


class InstallError(ValueError):
    pass


def digest_files(files):
    return hashlib.sha256(b"".join(name.encode() + b"\0" + body + b"\0"
                                   for name, body in sorted(files.items()))).hexdigest()


def read_regular(path, limit=MAX_FILE_BYTES):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or info.st_size > limit):
            raise InstallError("unsafe managed file: " + str(path))
        body = stream.read(limit + 1)
        if len(body) != info.st_size or len(body) > limit:
            raise InstallError("managed file changed while reading")
        return body


def safe_parent(path, home):
    path.parent.relative_to(home)
    if path.parent.resolve() != path.parent:
        raise InstallError("symlinked installation parent: " + str(path.parent))
    for parent in (path.parent, *path.parent.parents):
        if parent == home.parent:
            break
        if parent.exists():
            info = parent.stat()
            if not parent.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise InstallError("unsafe installation parent: " + str(parent))


def verify_release(release, releases):
    if (release.parent != releases or not re.fullmatch(r"[0-9a-f]{16}", release.name)
            or release.is_symlink() or not release.is_dir() or release.resolve() != release):
        raise InstallError("not a managed immutable release: " + str(release))
    entries = list(release.rglob("*"))
    if any(p.is_symlink() for p in entries):
        raise InstallError("symlink in managed release")
    if any(p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o022
           for p in (release, *entries)):
        raise InstallError("unsafe managed release ownership or permissions")
    names = {str(p.relative_to(release)) for p in entries if p.is_file()}
    manifest = None
    if MANIFEST in names:
        manifest = json.loads(read_regular(release / MANIFEST, 32768))
        if (not isinstance(manifest, dict) or set(manifest) != {"schema", "digest", "files"}
                or manifest["schema"] != 1 or not isinstance(manifest["files"], dict)):
            raise InstallError("invalid release manifest")
        expected = set(manifest["files"])
        if expected not in (set(SOURCES), V1_1_FILES) or names != expected | {MANIFEST}:
            raise InstallError("release file set changed")
    elif names != LEGACY_FILES and names != LEGACY_OBSERVER_FILES:
        raise InstallError("unrecognized legacy release")
    else:
        expected = names
    if any(name not in SOURCES for name in expected):
        raise InstallError("unknown release file")
    directories = {str(p.relative_to(release)) for p in entries if p.is_dir()}
    if directories != {"scripts"} or any(not p.is_dir() and not p.is_file() for p in entries):
        raise InstallError("release directory set changed")
    files = {name: read_regular(release / name) for name in expected}
    digest = digest_files(files)
    if release.name != digest[:16]:
        raise InstallError("managed release content drift")
    if manifest is not None and (manifest["digest"] != digest or manifest["files"] != {
            name: hashlib.sha256(body).hexdigest() for name, body in files.items()}):
        raise InstallError("release manifest content drift")
    return digest


def paths_for(home):
    return {
        "entry": home / ".local/bin/james-cloud-compute",
        "plist": home / "Library/LaunchAgents/com.james.cloud-compute.observer.plist",
        **{"skill:" + root: home / root / "james-cloud-compute" for root in SKILL_ROOTS},
    }


def layout(release, python):
    launcher = ("#!/bin/sh\nexec " + shlex.quote(str(python)) + " -B "
                + shlex.quote(str(release / "scripts/cloud_router.py")) + ' "$@"\n')
    plist = plistlib.dumps({
        "Label": "com.james.cloud-compute.observer",
        "ProgramArguments": [str(python), "-B", str(release / "scripts/cloud_router.py"),
                             "observe", "--refresh-provider", "--scheduled"],
        "RunAtLoad": True, "StartInterval": 60,
        "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null",
        "EnvironmentVariables": {"PYTHONNOUSERSITE": "1", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"},
    }).decode()
    return {"entry": {"kind": "file", "body": launcher, "mode": 0o700},
            "plist": {"kind": "file", "body": plist, "mode": 0o600},
            **{"skill:" + root: {"kind": "link", "target": str(release)} for root in SKILL_ROOTS}}


def snapshot(path):
    if not os.path.lexists(path):
        return None
    if path.is_symlink():
        return {"kind": "link", "target": os.readlink(path)}
    info = path.lstat()
    return {"kind": "file", "body": read_regular(path, 65536).decode(),
            "mode": stat.S_IMODE(info.st_mode)}


def inspect_install(paths, releases, python):
    before = {name: snapshot(path) for name, path in paths.items()}
    referenced = set()
    interpreters = set()
    for name, value in before.items():
        if value is None:
            continue
        if name.startswith("skill:"):
            if value["kind"] != "link":
                raise InstallError("conflicting skill entry: " + str(paths[name]))
            referenced.add(Path(value["target"]))
            continue
        if value["kind"] != "file":
            raise InstallError("conflicting installation: " + str(paths[name]))
        if name == "entry":
            lines = value["body"].splitlines()
            args = shlex.split(lines[1]) if len(lines) == 2 and lines[0] == "#!/bin/sh" else []
            if len(args) != 5 or args[0] != "exec" or args[2] != "-B" or args[4] != "$@":
                raise InstallError("unrecognized managed launcher")
            interpreter, script = args[1], args[3]
        else:
            args = plistlib.loads(value["body"].encode()).get("ProgramArguments", [])
            if len(args) != 6 or args[1] != "-B":
                raise InstallError("unrecognized managed observer")
            interpreter, script = args[0], args[2]
        script = Path(script)
        release = script.parent.parent
        if script != release / "scripts/cloud_router.py" or not Path(interpreter).is_absolute():
            raise InstallError("unrecognized managed execution path")
        referenced.add(release)
        interpreters.add(interpreter)
    if len(referenced) > 1 or len(interpreters) > 1:
        raise InstallError("installation points at mixed releases or interpreters")
    previous = next(iter(referenced), None)
    previous_python = next(iter(interpreters), str(python))
    if previous is not None:
        verify_release(previous, releases)
        expected = layout(previous, previous_python)
        if any(value is not None and value != expected[name] for name, value in before.items()):
            raise InstallError("managed installation drift")
    return before, previous, previous_python


def atomic_replace(path, before, after):
    if snapshot(path) != before:
        raise InstallError("installation changed concurrently: " + str(path))
    if after is None:
        path.unlink()
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".compute-install-", dir=path.parent)
    temporary = Path(temporary)
    try:
        if after["kind"] == "link":
            os.close(fd)
            temporary.unlink()
            temporary.symlink_to(after["target"], target_is_directory=True)
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(after["body"].encode())
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(after["mode"])
        if snapshot(path) != before:
            raise InstallError("installation changed before switch")
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            temporary.unlink()


def recover(journal, paths, releases, home):
    if not os.path.lexists(journal):
        return False
    transaction = json.loads(read_regular(journal, 200000))
    if (not isinstance(transaction, dict) or transaction.get("schema") != 1
            or set(transaction) != {"schema", "previous", "previous_python", "target", "python", "changes"}
            or not isinstance(transaction["changes"], dict)):
        raise InstallError("invalid pending install transaction")
    target = Path(transaction["target"])
    verify_release(target, releases)
    after_layout = layout(target, transaction["python"])
    before_layout = None
    if transaction["previous"] is not None:
        previous = Path(transaction["previous"])
        verify_release(previous, releases)
        before_layout = layout(previous, transaction["previous_python"])
    for name, change in transaction["changes"].items():
        if name not in paths or not isinstance(change, dict) or set(change) != {"before", "after"}:
            raise InstallError("invalid pending install path")
        if (change["after"] != after_layout[name] or (change["before"] is not None
                and (before_layout is None or change["before"] != before_layout[name]))):
            raise InstallError("unrecognized pending install content")
        safe_parent(paths[name], home)
        if snapshot(paths[name]) not in (change["before"], change["after"]):
            raise InstallError("pending install path changed; preserve for reconciliation")
    for name, change in reversed(list(transaction["changes"].items())):
        if snapshot(paths[name]) == change["after"]:
            atomic_replace(paths[name], change["after"], change["before"])
    journal.unlink()
    return True


def stage_release(files, releases):
    digest = digest_files(files)
    release = releases / digest[:16]
    if os.path.lexists(release):
        if verify_release(release, releases) != digest:
            raise InstallError("release digest collision")
        return release, digest
    stage = Path(tempfile.mkdtemp(prefix=".install-", dir=releases))
    try:
        for name, body in files.items():
            destination = stage / name
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                stream.write(body)
            destination.chmod(0o600)
        manifest = {"schema": 1, "digest": digest,
                    "files": {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}}
        (stage / MANIFEST).write_text(json.dumps(manifest, sort_keys=True) + "\n")
        (stage / MANIFEST).chmod(0o600)
        os.rename(stage, release)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    verify_release(release, releases)
    return release, digest


def install(source=None, home=None, python=None, rollback=None):
    source = Path(source or Path(__file__).resolve().parent)
    home = Path(home or Path.home()).resolve()
    python = Path(python or sys.executable).resolve()
    base = home / ".local/share/james-cloud-compute"
    releases = base / "releases"
    paths = paths_for(home)
    for path in (*paths.values(), releases / "placeholder"):
        safe_parent(path, home)
    files = None if rollback is not None else {name: read_regular(source / relative)
                                              for name, relative in SOURCES.items()}
    if rollback is not None and not re.fullmatch(r"[0-9a-f]{16}", rollback):
        raise InstallError("rollback requires an exact managed release name")
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(base / "install.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise InstallError("unsafe install lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = base / "install-transaction.json"
        recovered = recover(journal, paths, releases, home)
        before, previous, previous_python = inspect_install(paths, releases, python)
        if rollback is None:
            release, digest = stage_release(files, releases)
        else:
            release = releases / rollback
            digest = verify_release(release, releases)
        after = layout(release, python)
        selected = {name: path for name, path in paths.items()
                    if not name.startswith("skill:") or path.parent.is_dir()}
        changes = {name: {"before": before[name], "after": after[name]}
                   for name in selected if before[name] != after[name]}
        if changes:
            transaction = {"schema": 1, "previous": str(previous) if previous else None,
                           "previous_python": previous_python, "target": str(release),
                           "python": str(python), "changes": changes}
            atomic_replace(journal, None, {"kind": "file", "mode": 0o600,
                                          "body": json.dumps(transaction, sort_keys=True) + "\n"})
            try:
                for name, change in changes.items():
                    atomic_replace(paths[name], change["before"], change["after"])
                for name in selected:
                    if snapshot(paths[name]) != after[name]:
                        raise InstallError("install readback mismatch")
                verify_release(release, releases)
            except Exception:
                recover(journal, paths, releases, home)
                raise
            journal.unlink()
        return {"state": ("rolled_back" if rollback else "installed") if changes else "unchanged",
                "release": str(release), "digest": digest,
                "previous_release": str(previous) if previous else None,
                "skill_paths": [str(path) for name, path in selected.items() if name.startswith("skill:")],
                "verified": True, "recovered_interrupted_install": recovered,
                "observer_reload_required": "plist" in changes, "dispatch_changed": False}
    finally:
        os.close(lock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rollback", help="exact retained release name; never changes dispatch policy")
    args = parser.parse_args(argv)
    try:
        result = install(rollback=args.rollback)
    except (InstallError, OSError, ValueError, TypeError) as error:
        print(json.dumps({"state": "blocked", "reason": str(error)[:240]}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

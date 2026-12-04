"""Prepare a selective-context Antigravity job for the existing reviewed Hub.

This creates an immutable recipe, not permission to dispatch or consume quota.
Probe wall time must include at least 150 seconds for allocation and transfers.
Version 2 agent jobs are CPU-only: GPU device isolation has not been verified.
"""
import argparse
import json
from pathlib import Path
import tempfile

from compute_hub import Denied
from recipe_prepare import canonical_json, prepare_recipe, read_spec, source_bytes
from antigravity_worker import (ARCHIVE_SUFFIXES, CONFIG_NAME, CONTEXT_FILE_LIMIT, CONTEXT_TOTAL_LIMIT,
                                RECEIPT_LIMIT, RECEIPT_NAME, Blocked, archive_bytes, digest,
                                safe_target, secret_part, valid_digest, validate_config)


def prepare_agent(spec, catalog):
    fields = {"version", "operation", "data_class", "consent_ref", "prompt", "context",
              "outputs", "runtimes", "wall_seconds"}
    if (not isinstance(spec, dict) or set(spec) not in (fields, fields | {"model"})
            or type(spec["version"]) is not int or spec["version"] != 1
            or spec["operation"] not in ("probe", "execute")
            or spec["data_class"] not in ("public", "approved")
            or spec["data_class"] == "public" and spec["consent_ref"] is not None
            or spec["data_class"] == "approved" and not valid_digest(spec["consent_ref"])
            or type(spec["wall_seconds"]) is not int or not 30 <= spec["wall_seconds"] <= 600
            or spec["operation"] == "probe" and spec["wall_seconds"] < 150
            or spec["runtimes"] != ["CPU"]
            or not isinstance(spec["context"], list) or len(spec["context"]) > 15):
        raise Denied("invalid agent specification, classification, or runtime bounds")
    payloads, context, seen_sources, total = {}, [], set(), 0
    for index, item in enumerate(spec["context"]):
        if (not isinstance(item, dict) or set(item) != {"path", "target"}
                or not isinstance(item["path"], str) or not safe_target(item["target"])):
            raise Denied("only explicit files and safe relative context targets are eligible")
        path = Path(item["path"])
        if (str(path) in seen_sources or str(path) != item["path"] or any(secret_part(p) for p in path.parts)
                or path.suffix.casefold() in ARCHIVE_SUFFIXES
                or Path(item["target"]).suffix.casefold() in ARCHIVE_SUFFIXES):
            raise Denied("duplicate, secret, or archive context input is not eligible")
        raw = source_bytes(item["path"], CONTEXT_FILE_LIMIT)
        if archive_bytes(raw):
            raise Denied("archive input is not selective context")
        seen_sources.add(str(path))
        name = "context-%03d.dat" % index
        payloads[name] = raw
        context.append({"name": name, "target": item["target"], "bytes": len(raw), "sha256": digest(raw)})
        total += len(raw)
    if total > CONTEXT_TOTAL_LIMIT:
        raise Denied("selected context exceeds bounded transfer budget")
    config = {"version": 1, "operation": spec["operation"], "prompt": spec["prompt"],
              "context": context, "outputs": spec["outputs"], "model": spec.get("model"),
              "timeout_seconds": max(1, spec["wall_seconds"] - 30)}
    try:
        validate_config(config)
    except Blocked as exc:
        raise Denied(str(exc)) from exc
    config_raw = canonical_json(config)
    if len(config_raw) > 32768:
        raise Denied("agent configuration exceeds bounded input budget")
    payloads[CONFIG_NAME] = config_raw
    # Freeze selected bytes before prepare_recipe reads them; no filesystem tree,
    # symlink target, environment variable, or credential cache is copied.
    with tempfile.TemporaryDirectory(prefix="jcc-agent-prepare-") as temporary:
        source_dir = Path(temporary).resolve()
        for name, raw in payloads.items():
            path = source_dir / name
            path.write_bytes(raw)
            path.chmod(0o600)
        prepared = prepare_recipe({"version": 1,
            "script": str(Path(__file__).resolve().with_name("antigravity_worker.py")),
            "data_class": spec["data_class"], "consent_ref": spec["consent_ref"],
            "inputs": [{"name": name, "path": str(source_dir / name)} for name in payloads],
            "outputs": [{"name": x["name"], "max_bytes": x["max_bytes"]} for x in spec["outputs"]]
                       + [{"name": RECEIPT_NAME, "max_bytes": RECEIPT_LIMIT}],
            "runtimes": spec["runtimes"], "wall_seconds": spec["wall_seconds"]}, catalog)
    return {**prepared, "workload": "antigravity", "operation": spec["operation"],
            "context_files": len(context), "agent_execution_verified": False,
            "sandbox_required": True, "credential_transfer": False,
            "next_step": "Review the generated immutable recipe under existing Hub owner policy."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare_agent(read_spec(args.spec), Path.home().resolve() / ".local/state/ac-compute-hub/recipes")
    except (Denied, OSError, ValueError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:180]}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Prepare immutable local recipes for review; never grants or dispatches work."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from compute_hub import (Denied, GPUS, MAX_CODE_BYTES, MAX_TRANSFER_BYTES,
                         load_reviewed_recipe, private_dir, read_bounded_file,
                         valid_digest, valid_flat_name)

RUNTIMES = ("CPU", *GPUS)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def read_spec(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Denied("duplicate recipe specification key")
            result[key] = value
        return result
    try:
        return json.loads(read_bounded_file(Path(path), 32768), object_pairs_hook=unique)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, Denied):
            raise
        raise Denied("invalid recipe specification") from exc


def source_bytes(value, limit):
    if not isinstance(value, str):
        raise Denied("absolute source path required")
    path = Path(value)
    forbidden = {".git", ".ssh", ".gnupg", ".aws", "credentials", "credentials.json"}
    if (not path.is_absolute() or path.resolve() != path
            or any(p in forbidden or p == ".env" or p.startswith(".env.") for p in path.parts)
            or path.suffix.lower() in (".pem", ".key", ".p12", ".pfx", ".keychain", ".keychain-db")):
        raise Denied("secret, noncanonical or symlink source path is not eligible")
    return read_bounded_file(path, limit)


def prepare_recipe(spec, catalog):
    fields = {"version", "script", "data_class", "consent_ref", "inputs", "outputs", "runtimes", "wall_seconds"}
    if (not isinstance(spec, dict) or set(spec) != fields or type(spec["version"]) is not int
            or spec["version"] != 1 or spec["data_class"] not in ("public", "approved")
            or (spec["data_class"] == "public" and spec["consent_ref"] is not None)
            or (spec["data_class"] == "approved" and not valid_digest(spec["consent_ref"]))
            or type(spec["wall_seconds"]) is not int or not 30 <= spec["wall_seconds"] <= 600
            or not isinstance(spec["runtimes"], list) or not spec["runtimes"]
            or any(x not in RUNTIMES for x in spec["runtimes"])
            or len(set(spec["runtimes"])) != len(spec["runtimes"])):
        raise Denied("invalid recipe preparation contract or unapproved data")
    inputs, outputs = spec["inputs"], spec["outputs"]
    if (not isinstance(inputs, list) or len(inputs) > 16
            or not isinstance(outputs, list) or not 1 <= len(outputs) <= 16):
        raise Denied("invalid bounded input/output list")
    if any(not isinstance(x, dict) or set(x) != {"name", "path"}
           or not valid_flat_name(x["name"]) for x in inputs):
        raise Denied("invalid named input")
    if any(not isinstance(x, dict) or set(x) != {"name", "max_bytes"}
           or not valid_flat_name(x["name"]) or type(x["max_bytes"]) is not int
           or not 0 < x["max_bytes"] <= MAX_TRANSFER_BYTES for x in outputs):
        raise Denied("invalid output contract")
    if (len({x["name"] for x in inputs}) != len(inputs)
            or len({x["name"] for x in outputs}) != len(outputs)
            or sum(x["max_bytes"] for x in outputs) > MAX_TRANSFER_BYTES):
        raise Denied("duplicate names or excessive output budget")
    code = source_bytes(spec["script"], MAX_CODE_BYTES)
    if not code:
        raise Denied("empty recipe script")
    content = {"job.py": code}
    input_manifest = []
    size = 0
    for item in inputs:
        raw = source_bytes(item["path"], MAX_TRANSFER_BYTES)
        size += len(raw)
        if size > MAX_TRANSFER_BYTES:
            raise Denied("total input budget exceeded")
        content["inputs/" + item["name"]] = raw
        input_manifest.append({"name": item["name"], "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    manifest = {"version": 1, "data_class": spec["data_class"], "consent_ref": spec["consent_ref"],
                "script": {"bytes": len(code), "sha256": hashlib.sha256(code).hexdigest()},
                "inputs": input_manifest, "outputs": outputs, "gpus": spec["runtimes"],
                "wall_seconds": spec["wall_seconds"]}
    content["manifest.json"] = canonical_json(manifest)
    digest = hashlib.sha256(content["manifest.json"]).hexdigest()
    recipe = "recipe-" + digest
    catalog = Path(catalog)
    if not catalog.is_absolute() or catalog.resolve() != catalog:
        raise Denied("canonical recipe catalog required")
    catalog.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_dir(catalog)
    target = catalog / recipe
    if os.path.lexists(target):
        private_dir(target)
        for name, raw in content.items():
            if read_bounded_file(target / name, len(raw)) != raw:
                raise Denied("existing recipe bundle drift; never overwrite")
    else:
        target.mkdir(mode=0o700)
        (target / "inputs").mkdir(mode=0o700)
        for name, raw in content.items():
            fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as fp:
                fp.write(raw)
                fp.flush()
                os.fsync(fp.fileno())
    load_reviewed_recipe(catalog, recipe)
    return {"state": "prepared_for_review", "recipe": recipe, "manifest_sha256": digest,
            "data_class": spec["data_class"], "runtimes": spec["runtimes"],
            "input_bytes": size, "output_limit_bytes": sum(x["max_bytes"] for x in outputs),
            "wall_seconds": spec["wall_seconds"], "dispatch_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare_recipe(read_spec(args.spec), Path.home().resolve() / ".local/state/ac-compute-hub/recipes")
    except (Denied, OSError, ValueError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:180]}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

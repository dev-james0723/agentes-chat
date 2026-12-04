"""Synthetic fixture tests; these do not claim a live Colab/Antigravity run."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from compute_hub import Denied, load_reviewed_recipe
from agent_recipe import prepare_agent


class AgentRecipeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / "source.py"
        self.source.write_text("print('public synthetic fixture')\n")
        self.catalog = self.root / "recipes"
        self.spec = {"version": 1, "operation": "execute", "data_class": "public",
                     "consent_ref": None, "prompt": "Produce outputs/result.txt containing fixture-ok.",
                     "context": [{"path": str(self.source), "target": "src/source.py"}],
                     "outputs": [{"name": "result.txt", "max_bytes": 64,
                                  "sha256": hashlib.sha256(b"fixture-ok\n").hexdigest()}],
                     "runtimes": ["CPU"], "wall_seconds": 180}

    def test_recipe_uses_existing_hub_and_explicit_snapshot_only(self):
        (self.root / "unselected.txt").write_text("not selected")
        result = prepare_agent(self.spec, self.catalog)
        manifest = load_reviewed_recipe(self.catalog, result["recipe"])
        bundle = self.catalog / result["recipe"]
        self.assertEqual(manifest["gpus"], ["CPU"])
        self.assertEqual({x["name"] for x in manifest["inputs"]}, {"jcc-agent.json", "context-000.dat"})
        self.assertEqual({x["name"] for x in manifest["outputs"]}, {"result.txt", "agent-receipt.json"})
        config = json.loads((bundle / "inputs/jcc-agent.json").read_text())
        self.assertEqual(config["context"][0]["target"], "src/source.py")
        self.assertEqual(config["context"][0]["sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertNotIn(str(self.root), json.dumps(config))
        self.assertFalse(result["dispatch_authorized"])
        self.assertFalse(result["agent_execution_verified"])
        self.assertEqual(prepare_agent(self.spec, self.catalog)["recipe"], result["recipe"])
        self.source.write_text("changed fixture")
        self.assertNotEqual(prepare_agent(self.spec, self.catalog)["recipe"], result["recipe"])

    def test_explicit_agents_and_selected_skill_are_supported(self):
        spec = {**self.spec, "context": [{"path": str(self.source), "target": "AGENTS.md"}]}
        self.assertIn("recipe", prepare_agent(spec, self.catalog))
        spec["context"][0]["target"] = ".agents/skills/example/SKILL.md"
        self.assertIn("recipe", prepare_agent(spec, self.catalog))

    def test_scope_and_classification_fail_before_catalog_write(self):
        cases = [{**self.spec, "data_class": "private"},
                 {**self.spec, "data_class": "approved", "consent_ref": None},
                 {**self.spec, "runtimes": ["CPU", "CPU"]},
                 {**self.spec, "wall_seconds": 601},
                 {**self.spec, "sandbox_required": False},
                 {**self.spec, "prompt": ""},
                 {**self.spec, "outputs": []},
                 {**self.spec, "context": self.spec["context"] * 2},
                 {**self.spec, "context": [{"path": str(self.root) + "/./source.py", "target": "source.py"}]},
                 {**self.spec, "outputs": self.spec["outputs"] * 2}]
        for spec in cases:
            with self.subTest(spec=spec), self.assertRaises(Denied):
                prepare_agent(spec, self.catalog)
            self.assertFalse(self.catalog.exists())

    def test_symlinks_secrets_archives_and_unsafe_targets_are_rejected(self):
        secret = self.root / ".env"
        secret.write_text("fixture only")
        archive = self.root / "bundle.txt"
        archive.write_bytes(b"PK\x03\x04fixture archive")
        link = self.root / "linked.py"
        link.symlink_to(self.source)
        for path in [secret, archive, link, self.root]:
            spec = {**self.spec, "context": [{"path": str(path), "target": "safe.txt"}]}
            with self.subTest(path=path), self.assertRaises(Denied):
                prepare_agent(spec, self.catalog)
        for target in ["../oops", "/root/oops", "a/../b", "a\\b", ".ssh/id_rsa",
                       ".env", "outputs/fake.txt", "agent-receipt.json", ".agents/other/file"]:
            spec = {**self.spec, "context": [{"path": str(self.source), "target": target}]}
            with self.subTest(target=target), self.assertRaises(Denied):
                prepare_agent(spec, self.catalog)
        self.assertFalse(self.catalog.exists())

    def test_approved_input_requires_digest_and_probe_is_no_context(self):
        approved = {**self.spec, "data_class": "approved", "consent_ref": "a" * 64}
        self.assertIn("recipe", prepare_agent(approved, self.catalog))
        probe = {**self.spec, "operation": "probe", "prompt": "", "context": [], "outputs": []}
        result = prepare_agent(probe, self.catalog)
        manifest = load_reviewed_recipe(self.catalog, result["recipe"])
        self.assertEqual([x["name"] for x in manifest["outputs"]], ["agent-receipt.json"])
        for change in [{"context": self.spec["context"]}, {"prompt": "generate something"},
                       {"wall_seconds": 90}]:
            with self.assertRaises(Denied):
                prepare_agent({**probe, **change}, self.catalog)

    def test_agent_execution_is_cpu_only_until_gpu_isolation_is_verified(self):
        for runtimes in [["T4"], ["L4"], ["A100"], ["H100"], ["G4"], ["CPU", "T4"]]:
            with self.subTest(runtimes=runtimes), self.assertRaises(Denied):
                prepare_agent({**self.spec, "runtimes": runtimes}, self.catalog)
            self.assertFalse(self.catalog.exists())


if __name__ == "__main__":
    unittest.main()

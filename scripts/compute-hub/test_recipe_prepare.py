import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from compute_hub import Denied, load_reviewed_recipe
from recipe_prepare import prepare_recipe


class RecipePreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.catalog = self.root / "recipes"
        self.script = self.root / "job.py"
        self.script.write_text("from pathlib import Path\nPath('result.txt').write_text('ok')\n")
        self.input = self.root / "data.txt"
        self.input.write_text("public synthetic fixture\n")
        self.spec = {
            "version": 1, "script": str(self.script), "data_class": "public",
            "consent_ref": None, "inputs": [{"name": "data.txt", "path": str(self.input)}],
            "outputs": [{"name": "result.txt", "max_bytes": 1024}],
            "runtimes": ["CPU"], "wall_seconds": 90,
        }

    def test_prepares_immutable_bundle_without_dispatch_or_authority(self):
        result = prepare_recipe(self.spec, self.catalog)
        manifest = load_reviewed_recipe(self.catalog, result["recipe"])
        self.assertEqual(manifest["gpus"], ["CPU"])
        self.assertEqual(manifest["script"]["sha256"], hashlib.sha256(self.script.read_bytes()).hexdigest())
        self.assertEqual((self.catalog / result["recipe"] / "inputs/data.txt").read_bytes(), self.input.read_bytes())
        self.assertEqual(result["state"], "prepared_for_review")
        self.assertFalse(result["dispatch_authorized"])
        self.assertEqual(prepare_recipe(self.spec, self.catalog)["recipe"], result["recipe"])
        self.assertFalse((self.root / "owner-policy.json").exists())

    def test_changed_inputs_produce_a_different_digest(self):
        first = prepare_recipe(self.spec, self.catalog)
        self.input.write_text("different public fixture\n")
        second = prepare_recipe(self.spec, self.catalog)
        self.assertNotEqual(first["recipe"], second["recipe"])

    def test_unapproved_or_secret_inputs_fail_before_catalog_write(self):
        for bad in ({**self.spec, "data_class": "private"},
                    {**self.spec, "data_class": "unknown"},
                    {**self.spec, "data_class": "approved", "consent_ref": None},
                    {**self.spec, "unexpected": True},
                    {**self.spec, "runtimes": ["CPU", "CPU"]},
                    {**self.spec, "wall_seconds": 3600}):
            with self.assertRaises(Denied):
                prepare_recipe(bad, self.catalog)
            self.assertFalse(self.catalog.exists())
        secret = self.root / ".env"
        secret.write_text("not-a-real-credential")
        with self.assertRaises(Denied):
            prepare_recipe({**self.spec, "inputs": [{"name": "data.txt", "path": str(secret)}]}, self.catalog)
        self.assertFalse(self.catalog.exists())

    def test_symlinks_traversal_and_duplicate_names_rejected(self):
        link = self.root / "linked.py"
        link.symlink_to(self.script)
        cases = [{**self.spec, "script": str(link)},
                 {**self.spec, "inputs": [{"name": "../data", "path": str(self.input)}]},
                 {**self.spec, "inputs": self.spec["inputs"] * 2},
                 {**self.spec, "outputs": self.spec["outputs"] * 2}]
        for spec in cases:
            with self.assertRaises(Denied):
                prepare_recipe(spec, self.catalog)

    def test_existing_bundle_drift_is_not_overwritten(self):
        result = prepare_recipe(self.spec, self.catalog)
        target = self.catalog / result["recipe"] / "job.py"
        target.write_text("changed after preparation")
        with self.assertRaises(Denied):
            prepare_recipe(self.spec, self.catalog)
        self.assertEqual(target.read_text(), "changed after preparation")


if __name__ == "__main__":
    unittest.main()

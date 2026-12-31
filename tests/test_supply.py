"""Only local tooling. Never contact ECR or use a real signing key."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class SupplyTests(unittest.TestCase):
    def test_supplier_input_preserved_without_rebuild(self):
        script = Path("ci/publish.sh").resolve()
        registry = "111111111111.dkr.ecr.eu-west-1.amazonaws.com"
        images = {key:registry+"/"+key+"@sha256:"+"a"*64 for key in ("api","worker")}
        with tempfile.TemporaryDirectory() as folder:
            supplied = Path(folder)/"images.json"
            supplied.write_text(json.dumps(images))
            env = dict(PATH=os.environ["PATH"],REGISTRY=registry,SUPPLIED_IMAGES=str(supplied))
            subprocess.run(["bash",script],env=env,cwd=folder,check=True)
            result = json.loads((Path(folder)/"out/release.json").read_text())
            self.assertEqual(result,dict(images,source="supplier"))
            env["REGISTRY"] = registry.replace("eu-west-1","us-west-2")
            self.assertNotEqual(subprocess.run(["bash",script],env=env,cwd=folder).returncode,0)

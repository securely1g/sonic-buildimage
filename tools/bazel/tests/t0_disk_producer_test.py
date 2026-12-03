"""Exercise the producer handoff from the VS job's installer through the uploaded T0 disk."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]


class T0DiskProducerTest(unittest.TestCase):
    def test_build_uses_the_existing_installer_and_uploads_only_its_verified_disk(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/bazel-oci.yml").read_text())
        job = workflow["jobs"]["vs_container"]
        build = next(step for step in job["steps"] if step["name"] == "Install and boot the T0 disk")
        upload = next(step for step in job["steps"] if step.get("id") == "t0_disk_upload")
        self.assertEqual((build["if"], upload["if"]), ("inputs.t0_disk", "inputs.t0_disk"))
        self.assertEqual([Path(item).name for item in upload["with"]["path"].splitlines()],
                         ["sonic-vs.img.gz", "revision.txt", "SHA256SUMS"])

        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / "artifacts/vs").mkdir(parents=True)
            (work / "target").mkdir()
            installer = work / "target/sonic-vs.bin"
            installer.write_bytes(b"installer from the VS job")
            revision = "a" * 40
            (work / "artifacts/vs/build-revision.txt").write_text(revision + "\n")
            make = work / "make"
            make.write_text("#!/bin/bash\nset -eu\n"
                            '[[ "$*" == *"BLDENV=trixie sonic-slave-run"* ]]\n'
                            'command="${!#}"\nbash -ec "${command#SONIC_RUN_CMDS=}"\n'
                            'if [[ -n ${MUTATE_INSTALLER:-} ]]; then echo new > target/sonic-vs.bin; fi\n')
            make.chmod(0o755)
            bazel = work / "bazel"
            bazel.write_text("#!" + sys.executable + "\n" + """
import json, pathlib, sys
args = sys.argv[1:]
assert "--//tools/bazel/image/vs:kvm_installer=//:target/sonic-vs.bin" in args
assert "--remote_cache=grpc://cache.test" in args and "--jobs=2" in args
disk, = [arg for arg in args if arg.startswith("//")]
assert disk == "//tools/bazel/image/vs:sonic-vs.img.gz"
output = pathlib.Path("image-output").resolve()
output.write_bytes(b"disk:" + pathlib.Path("target/sonic-vs.bin").read_bytes())
events, = [arg.split("=", 1)[1] for arg in args if arg.startswith("--build_event_json_file=")]
pathlib.Path(events).write_text(json.dumps({"id": {"targetCompleted": {"label": disk}}, "completed": {
    "success": True, "outputGroup": [{"name": "default", "inlineFiles": [{"uri": output.as_uri()}]}]}}))
""")
            bazel.chmod(0o755)
            env = dict(PATH=str(work) + os.pathsep + os.defpath, PYTHONPATH=str(ROOT), GITHUB_SHA=revision,
                       BAZEL=str(bazel), BAZEL_CONTAINER_ARGS="--jobs=2", SONIC_BAZEL_REMOTE_CACHE="grpc://cache.test",
                       SONIC_CI_CONTAINER_LABEL="fixture=vs")
            def run(**overrides):
                return subprocess.run(["bash", "-c", build["run"]], cwd=work, env=dict(env, **overrides),
                                      capture_output=True, text=True)

            result = run(GITHUB_SHA="b" * 40)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((work / "image-output").exists())
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            artifact = work / "artifacts/t0"
            disk = (artifact / "sonic-vs.img.gz").read_bytes()
            self.assertEqual(disk, b"disk:" + installer.read_bytes())
            self.assertEqual((artifact / "revision.txt").read_text(), revision + "\n")
            self.assertEqual((artifact / "SHA256SUMS").read_text(),
                             hashlib.sha256(disk).hexdigest() + "  sonic-vs.img.gz\n")
            self.assertNotEqual(run(MUTATE_INSTALLER="1").returncode, 0)

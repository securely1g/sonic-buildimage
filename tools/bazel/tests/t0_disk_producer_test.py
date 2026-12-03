"""Exercise the producer handoff from the VS job's installer through the uploaded T0 disk."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]


class T0DiskProducerTest(unittest.TestCase):
    def test_only_the_configured_same_repository_pr_or_explicit_dispatch_selects_the_disk(self):
        job = yaml.safe_load((ROOT / ".github/workflows/bazel-oci.yml").read_text())["jobs"]["vs_container"]
        select = next(step for step in job["steps"] if step["name"] == "Select the single-ASIC T0 disk")
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", job["if"])
        self.assertEqual(select["env"]["T0_PR_BRANCH"], "${{ vars.BAZEL_VS_T0_PR_BRANCH }}")
        self.assertEqual(select["env"]["PR_SOURCE_REPOSITORY"], "${{ github.event.pull_request.head.repo.full_name }}")
        self.assertEqual(select["env"]["DISPATCH_T0"], "${{ inputs.t0_disk }}")
        repository = "example/sonic-buildimage"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "env"
            for event, source, head, configured, dispatch, expected in [
                ("pull_request", repository, "pilot", "pilot", "", 1),
                ("pull_request", "fork/sonic-buildimage", "pilot", "pilot", "", 0),
                ("pull_request", repository, "Pilot", "pilot", "", 0),
                ("pull_request", repository, "pilot", "", "", 0),
                ("push", repository, "pilot", "pilot", "", 0),
                ("workflow_dispatch", "", "", "", "true", 1),
                ("workflow_dispatch", "", "", "", "false", 0),
            ]:
                with self.subTest(event=event, source=source, head=head, configured=configured, dispatch=dispatch):
                    output.unlink(missing_ok=True)
                    subprocess.run(["bash", "-eu", "-c", select["run"]], check=True, env={
                        "GITHUB_ENV": str(output), "GITHUB_EVENT_NAME": event, "GITHUB_REPOSITORY": repository,
                        "PR_SOURCE_REPOSITORY": source, "GITHUB_HEAD_REF": head, "T0_PR_BRANCH": configured,
                        "DISPATCH_T0": dispatch,
                    })
                    self.assertEqual(output.read_text(), f"SONIC_VS_T0_DISK={expected}\n")

    def test_build_uses_the_existing_installer_and_uploads_only_its_verified_disk(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/bazel-oci.yml").read_text())
        job = workflow["jobs"]["vs_container"]
        build = next(step for step in job["steps"] if step["name"] == "Install and boot the T0 disk")
        upload = next(step for step in job["steps"] if step.get("id") == "t0_disk_upload")
        self.assertEqual(build["if"], "env.SONIC_VS_T0_DISK == '1'")
        self.assertEqual(upload["if"], build["if"])
        self.assertNotIn("sonic-slave-run", build["run"])
        self.assertIn("python3 -B -m tools.bazel.ci.build_t0_disk", build["run"])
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
            for name in ("make", "docker"):
                command = work / name
                command.write_text("#!/bin/sh\necho 'Unexpected container/build invocation' >&2\nexit 99\n")
                command.chmod(0o755)
            bazel = work / "bazel"
            bazel.write_text("#!" + sys.executable + "\n" + """
import json, os, pathlib, sys
args = sys.argv[1:]
startup = args[:args.index("build")]
assert "--batch" in startup
assert "--experimental_convenience_symlinks=ignore" in args
output_base, = [arg.split("=", 1)[1] for arg in startup if arg.startswith("--output_base=")]
events, = [arg.split("=", 1)[1] for arg in args if arg.startswith("--build_event_json_file=")]
assert pathlib.Path(output_base).parent == pathlib.Path(events).parent
cache = pathlib.Path(os.environ["SONIC_BAZEL_CACHE_SOURCE"])
assert pathlib.Path(output_base).parents[1] == cache
assert pathlib.Path(os.environ["BAZELISK_HOME"]) == cache / "bazelisk"
seen = pathlib.Path("seen-output-bases")
previous = seen.read_text().splitlines() if seen.exists() else []
assert output_base not in previous, "The boot action must not reuse an incremental action cache"
with seen.open("a") as stream:
    stream.write(output_base + "\\n")
assert "--//tools/bazel/image/vs:kvm_installer=//:target/sonic-vs.bin" in args
assert "--//tools/bazel/image/vs:kvm_require_acceleration=true" in args
assert "--remote_cache=grpc://cache.test" in args and "--jobs=2" in args
assert "--remote_upload_local_results=false" in args
assert "--experimental_remote_downloader=grpc://cache.test" in args
cache = pathlib.Path(os.environ["SONIC_BAZEL_CACHE_SOURCE"])
assert "--repository_cache=" + str(cache / "repository_cache") in args
disk_caches = [arg for arg in args if arg.startswith("--disk_cache=")]
assert disk_caches[-1] == ("--disk_cache=" if os.environ.get("NO_DISK_CACHE") else
                           "--disk_cache=" + str(cache / "disk_cache"))
# Extracted repositories can contain absolute links into the slave or an old
# output base. Each boot owns its extracted repositories alongside its output base.
contents_caches = [arg for arg in args if arg.startswith("--repo_contents_cache=")]
assert contents_caches == ["--repo_contents_cache=" + str(pathlib.Path(output_base).parent / "repos")]
assert "--distdir=" + str(cache / "distdir/ape-1.0.1") in args
assert "--distdir=" + str(cache / "distdir/rules_gzip-1.0.0") in args
assert not any("=/bazel_cache" in arg or "=/bazel_repo_contents_cache" in arg for arg in args)
disk, = [arg for arg in args if arg.startswith("//")]
assert disk == "//tools/bazel/image/vs:sonic-vs.img.gz"
assert args.count("build") == 1
output = pathlib.Path("image-output").resolve()
output.write_bytes(b"disk:" + pathlib.Path("target/sonic-vs.bin").read_bytes())
mode = os.environ.get("BAZEL_RESULT", "success")
if mode == "failed-action":
    print("KVM acceleration is required; refusing TCG fallback", file=sys.stderr)
    sys.exit(1)
if os.environ.get("MUTATE_INSTALLER"):
    pathlib.Path("target/sonic-vs.bin").write_bytes(b"unexpected replacement")
pathlib.Path(events).write_text(json.dumps({"id": {"targetCompleted": {"label": disk}}, "completed": {
    "success": mode != "failed-event", "outputGroup": [{"name": "default", "inlineFiles": [{"uri": output.as_uri()}]}]}}))
""")
            bazel.chmod(0o755)
            env = dict(PATH=str(work) + os.pathsep + os.defpath, PYTHONPATH=str(ROOT), GITHUB_SHA=revision,
                       BAZEL=str(bazel), BAZEL_CONTAINER_ARGS=(
                           "--jobs=2 --repo_contents_cache=/bazel_repo_contents_cache "
                           "--experimental_remote_downloader=grpc://cache.test "
                           "--distdir=/bazel_cache/distdir/ape-1.0.1 "
                           "--distdir=/bazel_cache/distdir/rules_gzip-1.0.0"),
                       SONIC_BAZEL_REMOTE_CACHE="grpc://cache.test", SONIC_BAZEL_REMOTE_UPLOAD="n",
                       SONIC_BAZEL_CACHE_SOURCE=str(work / "runner cache"),
                       SONIC_BAZEL_REPO_CONTENTS_SOURCE=str(work / "runner repo contents"))
            def run(**overrides):
                settings = {key: value for key, value in dict(env, **overrides).items() if value is not None}
                return subprocess.run(["bash", "-c", build["run"]], cwd=work, env=settings,
                                      capture_output=True, text=True)

            result = run(GITHUB_SHA="b" * 40)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((work / "image-output").exists())
            artifact = work / "artifacts/t0"
            result = run(SONIC_BAZEL_CACHE_SOURCE=None)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SONIC_BAZEL_CACHE_SOURCE", result.stderr)
            self.assertFalse((work / "image-output").exists())
            self.assertFalse(artifact.exists())

            for mode in ("failed-action", "failed-event"):
                with self.subTest(mode=mode):
                    result = run(BAZEL_RESULT=mode)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(artifact.exists())
                    if mode == "failed-action":
                        self.assertIn("KVM acceleration is required", result.stderr)

            for extra in (
                {},
                {"SONIC_BAZEL_REPO_CONTENTS_SOURCE": None},
                {"BAZEL_CONTAINER_ARGS": env["BAZEL_CONTAINER_ARGS"].replace(
                    "--repo_contents_cache=/bazel_repo_contents_cache", "")},
                {"NO_DISK_CACHE": "1", "BAZEL_CONTAINER_ARGS": env["BAZEL_CONTAINER_ARGS"] +
                 " --repo_contents_cache=/old/output-base/repos --disk_cache="},
            ):
                with self.subTest(extra=extra):
                    result = run(**extra)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    disk = (artifact / "sonic-vs.img.gz").read_bytes()
                    self.assertEqual(disk, b"disk:" + installer.read_bytes())
                    self.assertEqual((artifact / "revision.txt").read_text(), revision + "\n")
                    self.assertEqual((artifact / "SHA256SUMS").read_text(),
                                     hashlib.sha256(disk).hexdigest() + "  sonic-vs.img.gz\n")
                    result = run(BAZEL_RESULT="failed-action")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("KVM acceleration is required", result.stderr)
                    self.assertEqual((artifact / "sonic-vs.img.gz").read_bytes(), disk)
                    shutil.rmtree(artifact)

            result = run(MUTATE_INSTALLER="1")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAILED", result.stdout)
            self.assertFalse((artifact / "revision.txt").exists())
            self.assertFalse((artifact / "SHA256SUMS").exists())

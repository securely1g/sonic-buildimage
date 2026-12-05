"""Check the fork bridge against GitHub's PR, synthetic ref, tag and dispatch responses."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[3]
FORK = "securely1g/sonic-buildimage"
UPSTREAM = "sonic-net/sonic-buildimage"
HEAD, BASE, MERGE = "a" * 40, "b" * 40, "c" * 40
BRANCH = "pilot/test"
TAG = "bazel-t0-" + MERGE


class UpstreamTestImagesBridgeTest(unittest.TestCase):
    def setUp(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/bazel-upstream-test-images.yml").read_text())
        self.job = workflow["jobs"]["reconcile"]
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.script = Path(temporary.name) / "bridge.py"
        self.script.write_text(self.job["steps"][0]["run"])
        self.fork_head = HEAD
        self.master = BASE
        self.comparison = {"status": "diverged", "merge_base_commit": {"sha": "0" * 40}}
        self.parents = [BASE, HEAD]
        self.pull = {"number": 123, "state": "open", "mergeable": True,
                     "head": {"repo": {"id": 1159180294}, "ref": BRANCH, "sha": HEAD},
                     "base": {"repo": {"id": 53432472}, "ref": "master", "sha": BASE}}
        self.merge_ref = {"ref": "refs/pull/123/merge", "object": {"type": "commit", "sha": MERGE}}
        self.pulls = [{"number": 123}]
        self.pr_reads = self.absent_reads = 0
        self.pending_reads = set()
        self.tag = None
        self.create_race = False
        self.move_after_create = False
        self.runs = []
        self.writes = []
        self.env = {"PILOT_BRANCH": BRANCH, "GITHUB_REF": "refs/heads/" + BRANCH, "GITHUB_SHA": HEAD}

    def run_bridge(self):
        with mock.patch.dict(os.environ, self.env), mock.patch("time.sleep"), \
                mock.patch("subprocess.check_output", side_effect=self.gh):
            runpy.run_path(str(self.script))

    def gh(self, command):
        self.assertEqual(command[:4], ["gh", "api", "-H", "X-GitHub-Api-Version: 2026-03-10"])
        url = urlsplit(command[4])
        path = url.path.removeprefix("repos/")
        query = parse_qs(url.query)
        if path == FORK + "/git/ref/heads/" + BRANCH:
            value = {"object": {"sha": self.fork_head}}
        elif path == UPSTREAM + "/pulls":
            self.assertEqual(query, {"state": ["open"], "base": ["master"], "head": ["securely1g:" + BRANCH],
                                     "per_page": ["2"]})
            self.pr_reads += 1
            value = self.pulls if self.pr_reads > self.absent_reads else []
        elif path == UPSTREAM + "/pulls/123":
            value = self.pull
        elif path == UPSTREAM + "/git/matching-refs/pull/123/merge":
            value = [] if self.pr_reads in self.pending_reads else [self.merge_ref]
        elif path == UPSTREAM + "/git/ref/heads/master":
            value = {"object": {"sha": self.master}}
        elif path == UPSTREAM + "/git/commits/" + MERGE:
            value = {"parents": [{"sha": sha} for sha in self.parents]}
        elif path == UPSTREAM + "/compare/" + self.parents[0] + "..." + self.master:
            self.assertEqual(query, {"per_page": ["1"]})
            value = self.comparison
        elif path == FORK + "/git/matching-refs/tags/" + TAG:
            value = [{"ref": "refs/tags/" + TAG, "object": self.tag}] if self.tag else []
        elif path == FORK + "/git/refs":
            self.assertEqual(command[5:], ["-f", "ref=refs/tags/" + TAG, "-f", "sha=" + MERGE])
            self.writes.append("tag")
            self.tag = {"type": "commit", "sha": MERGE}
            if self.move_after_create:
                self.fork_head = "d" * 40
            if self.create_race:
                raise subprocess.CalledProcessError(1, command)
            value = {"object": self.tag}
        elif path == FORK + "/actions/workflows/bazel-oci.yml/runs":
            self.assertEqual(query, {"branch": [TAG], "event": ["workflow_dispatch"], "head_sha": [MERGE],
                                     "per_page": ["1"]})
            value = {"workflow_runs": self.runs}
        elif path == FORK + "/actions/workflows/bazel-oci.yml/dispatches":
            self.assertEqual(command[5:], ["-f", "ref=" + TAG, "-F", "inputs[t0_disk]=true",
                                           "-F", "inputs[skip_vs]=false"])
            self.writes.append("dispatch")
            value = {"html_url": "https://github.com/" + FORK + "/actions/runs/123"}
            self.runs.append(dict(value, event="workflow_dispatch", path=".github/workflows/bazel-oci.yml",
                                  repository={"id": 1159180294}, head_repository={"id": 1159180294},
                                  head_branch=TAG, head_sha=MERGE, status="queued", conclusion=None))
        else:
            self.fail("Unexpected GitHub API request: " + path)
        return json.dumps(value)

    def test_push_waits_for_the_new_pr_and_dispatches_its_verified_merge_once(self):
        self.absent_reads, self.pending_reads = 1, {2}
        self.create_race = True
        self.run_bridge()
        self.run_bridge()
        self.assertEqual(self.writes, ["tag", "dispatch"])

    def test_fork_and_base_identities_are_required_before_writes(self):
        for side in ("head", "base"):
            with self.subTest(side=side), mock.patch.dict(self.pull[side]["repo"], id=7):
                with self.assertRaisesRegex(ValueError, "identity"):
                    self.run_bridge()
        self.pulls *= 2
        with self.assertRaisesRegex(ValueError, "single"):
            self.run_bridge()
        self.assertEqual(self.writes, [])

    def test_only_an_exact_merge_ref_pointing_to_a_full_commit_sha_can_dispatch(self):
        for field, value in (("ref", "refs/pull/123/merge-backup"),
                             ("object", None), ("object", {"type": "tag", "sha": MERGE}),
                             ("object", {"type": "commit"}), ("object", {"type": "commit", "sha": 123}),
                             ("object", {"type": "commit", "sha": MERGE[:12]})):
            with self.subTest(field=field, value=value), mock.patch.dict(self.merge_ref, {field: value}):
                with self.assertRaisesRegex(SystemExit, "No current upstream test merge"):
                    self.run_bridge()
                self.assertEqual(self.writes, [])

    def test_retained_merge_uses_its_first_parent_after_master_and_pr_metadata_move(self):
        self.master = "d" * 40
        self.pull["base"]["sha"] = "e" * 40
        self.comparison["status"] = "ahead"
        # A positive commit count does not prove which first parent is in master.
        with self.assertRaisesRegex(SystemExit, "No current upstream test merge"):
            self.run_bridge()
        self.assertEqual(self.writes, [])
        self.comparison["merge_base_commit"]["sha"] = BASE
        # The canonical test ref can disappear briefly during the post-tag recheck.
        self.pending_reads = {self.pr_reads + 2}
        self.run_bridge()
        self.assertEqual(self.writes, ["tag", "dispatch"])

    def test_existing_failed_producer_is_reported_and_a_mismatched_run_is_rejected(self):
        self.run_bridge()
        self.runs[0].update(status="completed", conclusion="failure")
        with self.assertRaisesRegex(SystemExit, "Existing test image producer failure"):
            self.run_bridge()
        self.runs[0]["head_repository"]["id"] = 1
        with self.assertRaisesRegex(ValueError, "Unexpected test image producer run"):
            self.run_bridge()
        self.assertEqual(self.writes, ["tag", "dispatch"])

    def test_stale_merge_parents_and_preexisting_tag_mismatches_cannot_dispatch(self):
        for parents in ([HEAD, BASE], ["d" * 40, HEAD], [BASE, "e" * 40]):
            with self.subTest(parents=parents):
                self.parents = parents
                with self.assertRaisesRegex(SystemExit, "No current upstream test merge"):
                    self.run_bridge()
        self.parents = [BASE, HEAD]
        self.tag = {"type": "commit", "sha": "f" * 40}
        with self.assertRaisesRegex(ValueError, "different object"):
            self.run_bridge()
        self.assertEqual(self.writes, [])

    def test_stale_push_and_concurrent_head_change_do_not_dispatch(self):
        self.fork_head = "d" * 40
        with self.assertRaises(SystemExit) as stopped:
            self.run_bridge()
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(self.writes, [])
        self.fork_head, self.move_after_create = HEAD, True
        with self.assertRaises(SystemExit):
            self.run_bridge()
        self.assertEqual(self.writes, ["tag"])

    def test_write_token_only_runs_on_the_opted_in_fork_branch_without_a_checkout(self):
        self.assertIn("github.repository_id == '1159180294'", self.job["if"])
        self.assertIn("vars.BAZEL_VS_T0_UPSTREAM_BRANCH != ''", self.job["if"])
        self.assertIn("github.ref_name == vars.BAZEL_VS_T0_UPSTREAM_BRANCH", self.job["if"])
        self.assertEqual(self.job["runs-on"], "ubuntu-24.04")
        self.assertEqual(self.job["permissions"], {"actions": "write", "contents": "write"})
        self.assertEqual(len(self.job["steps"]), 1)
        self.assertNotIn("uses", self.job["steps"][0])
        self.env["GITHUB_REF"] = "refs/heads/PILOT/test"
        with self.assertRaisesRegex(SystemExit, "exact opted-in branch"):
            self.run_bridge()
        self.assertEqual(self.writes, [])

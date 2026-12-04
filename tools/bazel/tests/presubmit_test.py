"""Exercise presubmit selection in real Git worktrees without fetching a Bazel graph."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PRESUBMIT = Path(__file__).resolve().parents[1] / "presubmit"

# Record the exact arguments and working directory. Keep the fake graph small so
# the tests can distinguish selecting a package from running its resolved tests.
RECORDER = '''
import json, os, sys
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["COMMAND_LOG"], "a") as log:
    print(json.dumps([name, args, os.getcwd()]), file=log)
if name == "bazel" and args[0] == "query":
    if os.environ.get("QUERY_OUTPUT"):
        print(os.environ["QUERY_OUTPUT"])
    sys.exit(int(os.environ.get("QUERY_STATUS", "0")))
if name == "bazel" and args[0] == "test":
    sys.exit(int(os.environ.get("TEST_STATUS", "0")))
if name == "go-lock" and args == ["--check"]:
    sys.exit(int(os.environ.get("LOCK_STATUS", "0")))
sys.exit(42)
'''


class PresubmitTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="bazel presubmit ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "checkout"
        self.root.mkdir()
        self.log = self.root.parent / "commands.jsonl"
        self.bazel = self.root.parent / "bin/bazel"
        self.bazel.parent.mkdir()
        lock = self.root / "tools/bazel/go-lock"
        self.git("init", "-q", "-b", "master")
        self.git("config", "user.email", "presubmit@example.invalid")
        self.git("config", "user.name", "Presubmit test")
        self.git("config", "commit.gpgSign", "false")
        lock.parent.mkdir(parents=True)
        for tool in (self.bazel, lock):
            tool.write_text(f"#!{sys.executable}\n" + RECORDER)
            tool.chmod(0o755)
        self.write("tools/bazel/tests/BUILD.bazel")
        self.write("tools/bazel/image/vs/BUILD.bazel")
        self.write("BUILD.bazel")
        self.write(".bazelignore", "ignored\n")
        self.write("ignored/BUILD.bazel")
        for package in ("first", "second", "third", "src/sonic-config-engine"):
            self.write(f"{package}/BUILD.bazel")
            self.write(f"{package}/input.py")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.git("update-ref", "refs/remotes/origin/master", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def write(self, name, text="fixture\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def invoke(self, *args, cwd=None, **env):
        self.log.write_text("")
        result = subprocess.run(
            [str(PRESUBMIT), *args], cwd=cwd or self.root, capture_output=True, text=True,
            env={**os.environ, "BAZEL": str(self.bazel), "COMMAND_LOG": str(self.log),
                 "PATH": f"{self.bazel.parent}{os.pathsep}{os.environ['PATH']}", **env},
        )
        calls = []
        for line in self.log.read_text().splitlines():
            name, arguments, directory = json.loads(line)
            self.assertEqual(directory, str(self.root))
            calls.append([name, *arguments])
        return result, calls

    def test_tracks_both_sides_of_rename_and_working_changes_from_subdirectory(self):
        self.git("mv", "first/input.py", "second/moved.py")
        (self.root / "third/input.py").unlink()
        self.write("src/sonic-config-engine/odd\nname with tab\t.py")
        expected = ["//first:first_test", "//second:second_test", "//third:third_test",
                    "//src/sonic-config-engine:sonic_cfggen_cli_test"]
        result, calls = self.invoke(cwd=self.root / "second", QUERY_OUTPUT="\n".join(expected))
        self.assertEqual(result.returncode, 0, result.stderr)
        queries = [" ".join(call) for call in calls if call[:2] == ["bazel", "query"]]
        for package in ("first", "second", "third", "src/sonic-config-engine"):
            self.assertIn(f"//{package}:", " ".join(queries))
        targets = [arg for call in calls if call[:2] == ["bazel", "test"] for arg in call]
        self.assertIn("--keep_going", targets)
        self.assertCountEqual([arg for arg in targets if arg.startswith("//")], expected)

    def test_newline_inside_git_path_does_not_invent_another_changed_package(self):
        self.write("first/odd name\nsecond/nested\tfile.py")
        result, calls = self.invoke("--list", QUERY_OUTPUT="//first:owner_test")
        self.assertEqual(result.returncode, 0, result.stderr)
        queries = " ".join(" ".join(call) for call in calls)
        self.assertIn("//first:", queries)
        self.assertNotIn("//second:", queries)

    def test_explicit_base_uses_merge_base_and_list_skips_execution(self):
        self.git("checkout", "-qb", "feature")
        self.write("first/input.py", "branch work\n")
        self.git("commit", "-qam", "feature change")
        self.git("checkout", "-q", "master")
        self.write("second/input.py", "base-only work\n")
        self.git("commit", "-qam", "master advanced")
        self.git("checkout", "-q", "feature")
        result, calls = self.invoke("--base", "master", "--list", QUERY_OUTPUT="//first:owner_test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("//first:owner_test", result.stdout)
        self.assertTrue(calls)
        self.assertTrue(all(call[:2] == ["bazel", "query"] for call in calls), calls)
        queries = " ".join(" ".join(call) for call in calls)
        self.assertIn("//first:", queries)
        self.assertNotIn("//second:", queries)

    def test_gnmi_gitlink_only_runs_root_zip_check(self):
        self.write(".gitmodules", '[submodule "gnmi"]\n\tpath = src/sonic-gnmi\n\turl = ../gnmi\n')
        (self.root / "src/sonic-gnmi").mkdir()
        self.git("add", ".gitmodules")
        self.git("update-index", "--add", "--cacheinfo", "160000", self.git("rev-parse", "HEAD"), "src/sonic-gnmi")
        self.git("commit", "-qm", "old gnmi pin")
        self.git("update-index", "--cacheinfo", "160000", self.git("rev-parse", "HEAD"), "src/sonic-gnmi")
        result, calls = self.invoke("--base", "HEAD")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [["go-lock", "--check"]])

    def test_unowned_and_ignored_changes_do_not_invoke_tools(self):
        self.write("doc/notes.md")
        self.write("ignored/source.py")
        for args in ([], ["--needs-bazel"]):
            with self.subTest(args=args):
                result, calls = self.invoke(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [])
                if args:
                    self.assertEqual(result.stdout, "false\n")

    def test_empty_graph_skips_tests_and_list_only_displays_go_lock(self):
        self.write("first/input.py", "edited\n")
        self.write("tools/bazel/go/go.zip.sums.json", "{}\n")
        result, calls = self.invoke("--list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("go-lock --check", result.stdout)
        self.assertTrue(calls)
        self.assertTrue(all(call[:2] == ["bazel", "query"] for call in calls), calls)
        result, calls = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(["go-lock", "--check"], calls)
        self.assertFalse(any(call[:2] == ["bazel", "test"] for call in calls))

    def test_unavailable_base_fails_before_running_checks(self):
        self.write("first/input.py", "edited\n")
        for args in ([], ["--needs-bazel"]):
            with self.subTest(args=args):
                result, calls = self.invoke("--base", "missing-base", *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])

    def test_explicit_consumer_is_included_in_test_discovery(self):
        self.write("first/input.py", "edited\n")
        result, calls = self.invoke("--include", "//second:all", "--include", "//third:third_test", "--list")
        self.assertEqual(result.returncode, 0, result.stderr)
        query = next(call[-1] for call in calls if call[:2] == ["bazel", "query"])
        for pattern in ("//first:*", "//second:all", "//third:third_test"):
            self.assertIn(pattern, query)

    def test_include_can_check_a_consumer_on_a_clean_checkout(self):
        label = "//second:consumer_test"
        result, calls = self.invoke("--include", label, QUERY_OUTPUT=label)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(call[:2] == ["bazel", "test"] and label in call for call in calls))

    def test_host_suite_runs_without_a_bazel_target_and_propagates_failure(self):
        self.write("tools/bazel/tests/probe_test.py", """import os
import unittest

class Probe(unittest.TestCase):
    def test_probe(self):
        self.assertFalse(os.environ.get("PROBE_SHOULD_FAIL"))
""")
        result, calls = self.invoke("--list", PROBE_SHOULD_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("probe_test.py", result.stdout)
        query = next(call[-1] for call in calls if call[:2] == ["bazel", "query"])
        self.assertIn("attr(", query)
        self.assertIn("srcs", query)
        self.assertIn("probe_test", query)
        owner = "//tools/bazel/tests:differently_named_test"
        result, calls = self.invoke(QUERY_OUTPUT=owner)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(call[:2] == ["bazel", "test"] and owner in call for call in calls))
        result, calls = self.invoke(PROBE_SHOULD_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("test_probe", result.stderr + result.stdout)
        self.assertFalse(any(call[:2] == ["bazel", "test"] for call in calls))

    def test_vs_package_selection_excludes_real_installer_acceptance(self):
        self.write("tools/bazel/image/vs/dpkg_state.py")
        result, calls = self.invoke("--list")
        self.assertEqual(result.returncode, 0, result.stderr)
        query = next(call[-1] for call in calls if call[:2] == ["bazel", "query"])
        self.assertIn("//tools/bazel/image/vs:*", query)
        self.assertIn("except", query)
        self.assertIn("//tools/bazel/image/vs:sonic_vs_test", query)
        self.assertIn("manual", query)

    def test_needs_bazel_only_prints_plan_without_running_checks(self):
        def assert_plan(expected, *args):
            result, calls = self.invoke("--needs-bazel", *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, expected + "\n")
            self.assertEqual(calls, [])

        assert_plan("false")
        assert_plan("true", "--include", "//second:consumer_test")
        self.write("tools/bazel/go/go.zip.sums.json", "{}\n")
        assert_plan("true")
        (self.root / "tools/bazel/go/go.zip.sums.json").unlink()
        self.write("first/input.py", "edited\n")
        assert_plan("true")

    def test_failure_of_either_check_is_reported_and_both_are_attempted(self):
        self.write("first/input.py", "edited\n")
        self.write("tools/bazel/go/go.zip.sums.json", "{}\n")
        for failure in ("QUERY_STATUS", "TEST_STATUS", "LOCK_STATUS"):
            with self.subTest(failure=failure):
                result, calls = self.invoke(QUERY_OUTPUT="//first:owner_test", **{failure: "1"})
                self.assertNotEqual(result.returncode, 0, calls)
                self.assertIn(["go-lock", "--check"], calls)
                self.assertTrue(any(call[:2] == ["bazel", "query"] for call in calls))
                ran_tests = any(call[:2] == ["bazel", "test"] for call in calls)
                self.assertEqual(ran_tests, failure != "QUERY_STATUS")


if __name__ == "__main__":
    unittest.main()

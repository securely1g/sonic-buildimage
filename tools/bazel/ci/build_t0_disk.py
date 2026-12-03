"""Install the VS job's existing ONIE installer on its runner, requiring KVM."""

import os
from pathlib import Path
import subprocess
import tempfile

from tools.bazel import build_container_batch, build_helpers
from tools.bazel.ci.vs_host_base import bazel_binary


def main():
    vs = "//tools/bazel/image/vs:"
    disk = vs + "sonic-vs.img.gz"
    cache_directory = os.environ.get("SONIC_BAZEL_CACHE_SOURCE")
    options = build_container_batch.build_options({
        vs + "kvm_installer": "//:target/sonic-vs.bin",
        vs + "kvm_require_acceleration": "true",
    }, "amd64", cache_directory=cache_directory)
    # The build slave mounts these runner-owned caches at fixed paths. Keep
    # the same caches and explicit overrides when invoking Bazel on the host.
    for index, option in enumerate(options):
        flag, equals, value = option.partition("=")
        if flag not in ("--repository_cache", "--disk_cache", "--repo_contents_cache", "--distdir"):
            continue
        for mount, variable in (("/bazel_cache", "SONIC_BAZEL_CACHE_SOURCE"),
                                ("/bazel_repo_contents_cache", "SONIC_BAZEL_REPO_CONTENTS_SOURCE")):
            if value == mount or value.startswith(mount + "/"):
                source = os.environ.get(variable)
                if not source:
                    raise ValueError(f"Runner cache mapping requires {variable} for {option}")
                options[index] = flag + equals + str(Path(source).expanduser().resolve()) + value[len(mount):]
                break
    # The installer populates the mounted Bazelisk cache. The runner needs no
    # Bazel installation on PATH. Explicit binary paths support local runs.
    bazel = os.environ.get("BAZEL", "bazel")
    if bazel == "bazel":
        try:
            bazel = bazel_binary()
        except ValueError:
            raise SystemExit("Runner could not find the verified Make build's Bazel binary in its Bazelisk cache or PATH") from None
    # Keep multi-GiB disk outputs on the runner's prepared build volume.
    with tempfile.TemporaryDirectory(prefix="t0-", dir=cache_directory) as directory:
        events = Path(directory) / "disk.jsonl"
        # no-cache on the VM action excludes disk/remote hits, but Bazel's
        # incremental action cache can still skip an up-to-date local output.
        # Use a private batch invocation so every run checks this runner's KVM.
        subprocess.run([
            bazel, "--batch", "--output_base=" + str(Path(directory) / "bazel"),
            build_container_batch.EXPORT_POLICY, "build", *options,
            # The Make checkout already has its own bazel-bin/bazel-out links.
            "--experimental_convenience_symlinks=ignore",
            "--build_event_json_file=" + str(events),
            "--nobuild_event_json_file_path_conversion",
            "--experimental_build_event_output_group_mode=default=inline_only",
            disk,
        ], check=True)
        output = build_container_batch.archive_outputs(events, {disk})[disk]
        build_helpers.export_archive(output, Path("artifacts/t0/sonic-vs.img.gz"))


if __name__ == "__main__":
    main()

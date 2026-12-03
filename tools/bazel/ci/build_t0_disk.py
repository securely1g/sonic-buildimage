"""Install the VS job's ONIE installer onto the single-ASIC T0 disk in its build slave."""

import os
from pathlib import Path
import subprocess
import tempfile

from tools.bazel import build_container_batch, build_helpers


def main():
    vs = "//tools/bazel/image/vs:"
    disk = vs + "sonic-vs.img.gz"
    options = build_container_batch.build_options({vs + "kvm_installer": "//:target/sonic-vs.bin"}, "amd64")
    with tempfile.TemporaryDirectory() as directory:
        events = Path(directory) / "disk.jsonl"
        subprocess.run([
            os.environ.get("BAZEL", "bazel"), build_container_batch.EXPORT_POLICY, "build", *options,
            "--build_event_json_file=" + str(events),
            "--nobuild_event_json_file_path_conversion",
            "--experimental_build_event_output_group_mode=default=inline_only",
            disk,
        ], check=True)
        output = build_container_batch.archive_outputs(events, {disk})[disk]
        build_helpers.export_archive(output, Path("artifacts/t0/sonic-vs.img.gz"))


if __name__ == "__main__":
    main()

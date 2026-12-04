import errno, grp, json, os, stat, subprocess, sys


def runner_kvm_prefix():
    """Try the device's kvm group only when the runner cannot open it directly."""
    device = "/dev/kvm"
    try:
        with open(device, "r+b", buffering=0):
            return []
    except OSError as error:
        if error.errno != errno.EACCES:
            return []

    uid, gid = os.getuid(), os.getgid()
    if not uid or (uid, gid) != (os.geteuid(), os.getegid()):
        return []
    try:
        info = os.stat(device, follow_symlinks=False)
        kvm_group = grp.getgrnam("kvm").gr_gid
    except (KeyError, OSError):
        return []
    groups = set(os.getgroups())
    if (not stat.S_ISCHR(info.st_mode) or not kvm_group or info.st_gid != kvm_group
            or kvm_group == gid or kvm_group in groups):
        return []
    groups.add(kvm_group)
    prefix = [
        "/usr/bin/sudo", "-n", "--", "/usr/bin/setpriv",
        f"--reuid={uid}", f"--regid={gid}", "--groups=" + ",".join(map(str, sorted(groups))),
        "--no-new-privs", "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all", "--",
    ]
    # Check both the KVM API version and creation of an empty VM as the runner.
    # The pinned QEMU still makes the final acceleration decision inside Bazel.
    probe = """
import fcntl, os, sys
with open("/dev/kvm", "r+b", buffering=0) as device:
    if fcntl.ioctl(device, 0xAE00, 0) != 12:
        sys.exit(1)
    os.close(fcntl.ioctl(device, 0xAE01, 0))
"""
    try:
        result = subprocess.run([*prefix, "/usr/bin/python3", "-I", "-c", probe],
                                env={"PATH": os.defpath}, stdin=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode:
        return []
    print("The runner can create a VM with the supplementary kvm group.", flush=True)
    return prefix

def run_disk_build(command, try_kvm_group):
    prefix = runner_kvm_prefix() if try_kvm_group else []
    if not prefix:
        subprocess.run(command, check=True)
        return
    # Restore the build environment after setpriv drops root. This keeps the
    # original HOME and caches without passing build credentials on argv or
    # exposing the privileged launcher to checkout-controlled environment hooks.
    exec_user = ("import json, os, sys\n"
                 "os.chdir(sys.argv[1])\n"
                 "os.execvpe(sys.argv[2], sys.argv[2:], json.load(sys.stdin))")
    subprocess.run([*prefix, "/usr/bin/python3", "-I", "-c", exec_user, os.getcwd(), *command],
                   env={"PATH": os.defpath}, input=json.dumps(dict(os.environ)).encode(), check=True)

run_disk_build(sys.argv[1:], True)

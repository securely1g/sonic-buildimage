import json
import os
import stat
import subprocess
import sys

qemu, firmware = sys.argv[1:3]
try:
    device = os.stat("/dev/kvm")
    print("KVM device mode", stat.filemode(device.st_mode), "gid", device.st_gid,
          "process groups", os.getgroups(), flush=True)
except FileNotFoundError:
    print("KVM device missing", flush=True)
commands = ("qmp_capabilities", "cont", "query-status", "query-kvm", "stop", "quit")
request = "".join(json.dumps({"execute": c, "id": c}) + "\n" for c in commands)
mode = sys.argv[3] if len(sys.argv) == 4 else "ordinary"
prefix = {
    "ordinary": [],
    "sudo": ["/usr/bin/sudo", "-n", "--"],
    "kvm-group": ["/usr/bin/sudo", "-n", "-u", "#" + str(os.getuid()), "-g", "kvm", "--"],
}[mode]
result = subprocess.run(
    [*prefix, qemu, "-L", firmware, "-machine", "q35,smm=on,accel=kvm",
     "-cpu", "qemu64,+ssse3", "-m", "128", "-nodefaults", "-display", "none",
     "-S", "-qmp", "stdio"], input=request, capture_output=True, text=True, timeout=30,
)
if result.stderr:
    print(result.stderr.strip(), file=sys.stderr)
result.check_returncode()
replies = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
answers = {reply["id"]: reply["return"] for reply in replies if "return" in reply and "id" in reply}
if set(answers) != set(commands):
    raise SystemExit(f"QMP requests failed: {replies}")
print("QMP guest state", answers["query-status"], "accelerator", answers["query-kvm"], flush=True)
if answers["query-kvm"].get("enabled") is not True or answers["query-status"].get("running") is not True:
    raise SystemExit("QEMU did not run the guest on KVM")

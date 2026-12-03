"""Install the configured VS installer with ONIE and boot the published QCOW2."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pexpect

from check_install import check_boot
from install_sonic import install_from_onie


MIB = 1024 * 1024
# The published VM has no testbed interfaces or neighbors yet. Validate the
# routing image selected by its package database (including debug builds).
# The downstream KVM jobs provision T0/T1 before exercising routing.
ROUTING_REPO = """jq -er '.["fpm-frr"] | select(.installed) | .repository' /var/lib/sonic-package-manager/packages.json"""
ROUTING_IMAGE = f'repo=$({ROUTING_REPO}) && docker image inspect -- "$repo:latest" >/dev/null'
INVENTORY = "/usr/share/sonic/docker-image-inventory.json"
RECEIPT = "/var/lib/docker/.sonic-images-loaded"
BOOT_BUNDLE = f"test -e {INVENTORY} || test -x /usr/lib/docker/sonic-load-images"
DOCKER_START_STATE = (
    'case "$(systemctl show docker.service -p ActiveState --value)" in '
    "active) true ;; activating|inactive) (exit 75) ;; *) false ;; esac"
)
VERIFIED_ROUTING_IMAGE = (
    f'checksum=$(sha256sum {INVENTORY}) && receipt=$(sudo -n cat {RECEIPT}) && '
    'test "${checksum%% *}" = "$receipt" && '
    f'repo=$({ROUTING_REPO}) && '
    f"""expected=$(jq -er --arg tag "$repo:latest" '.[$tag]' {INVENTORY}) && """
    """actual=$(docker image inspect --format '{{.Id}}' -- "$repo:latest") && """
    'test "$actual" = "$expected" && '
    'printf "Verified Docker inventory %s and %s:latest %s\\n" "$receipt" "$repo" "$actual"'
)


def prepare_media(args):
    """Populate a single read-only installer disk shared by all VM variants."""
    installer_size = args.installer.stat().st_size
    if not installer_size:
        raise ValueError("empty ONIE installer")
    # Make uses a 6 GiB ext2 disk. Leave room for ext2 metadata if a larger
    # debug installer is selected. Sparse truncation needs no loop device.
    size_mib = max(6144, (installer_size + MIB - 1) // MIB + 512)
    with args.output.open("wb") as media:
        media.truncate(size_mib * MIB)
    # Directory import is built into e2fsprogs. Importing a TAR from stdin
    # requires an optional libarchive plugin absent on the native CI runner.
    with tempfile.TemporaryDirectory(dir=args.output.parent) as staging:
        payload = Path(staging) / "onie-installer.bin"
        shutil.copyfile(args.installer, payload)
        payload.chmod(0o755)
        subprocess.run(
            [args.mke2fs, "-q", "-F", "-t", "ext2", "-E", "root_owner=0:0",
             "-d", staging, args.output],
            check=True,
        )


def setting(path, name):
    match = re.search(r"^" + name + r"\s*=\s*([^\s#]+)\s*$", path.read_text(), re.MULTILINE)
    if not match:
        raise ValueError(f"missing {name} in {path}")
    return match[1]


def drive(path, options):
    # QEMU's -drive syntax escapes a literal comma by doubling it.
    return "file=" + str(path).replace(",", ",,") + "," + options


def virtio_disk(path, image_format, serial, readonly=False):
    options = f"format={image_format},if=none,id={serial}"
    if readonly:
        options += ",readonly=on"
    return ["-drive", drive(path, options), "-device", f"virtio-blk-pci,drive={serial},serial={serial}"]


def onie_scratch_disks(directory, media):
    """Size sparse, installation-only staging and swap disks for this installer."""
    # The media already accounts for the installer size and ext2 overhead.
    disks = []
    for serial in ("onie-staging", "onie-swap"):
        path = directory / (serial + ".raw")
        with path.open("xb") as scratch:
            scratch.truncate(media.stat().st_size)
        disks.extend(virtio_disk(path, "raw", serial))
    return disks


def probe_kvm(args):
    """Ask the action's pinned QEMU which accelerator runs the VS machine."""
    requests = "\n".join(json.dumps(request) for request in (
        {"execute": "qmp_capabilities"},
        {"execute": "query-kvm", "id": "kvm"},
        {"execute": "quit"},
    )) + "\n"
    try:
        result = subprocess.run([
            args.qemu, "-L", args.qemu_data,
            "-machine", "q35,smm=on,accel=kvm:tcg", "-cpu", "qemu64,+ssse3",
            "-m", "128", "-nodefaults", "-display", "none", "-S", "-qmp", "stdio",
        ], input=requests, capture_output=True, text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        detail = getattr(error, "stderr", None) or str(error)
        raise RuntimeError(f"QEMU accelerator probe failed: {detail}") from None
    try:
        replies = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        for reply in replies:
            if "error" in reply:
                raise ValueError(f"QMP command failed: {reply['error']}")
        state, = [reply["return"] for reply in replies if reply.get("id") == "kvm"]
        enabled, present = state["enabled"], state["present"]
        if type(enabled) is not bool or type(present) is not bool or (enabled and not present):
            raise ValueError(f"inconsistent KVM state: {state}")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise RuntimeError(f"Invalid QMP query-kvm response: {error}") from None
    accelerator = "kvm" if enabled else "tcg"
    print(f"VS disk: QMP query-kvm reported present={present}, enabled={enabled}; selected {accelerator}", flush=True)
    if not enabled and result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr, flush=True)
    return accelerator


@contextmanager
def guest(args, disk, nvram, installing, scratch_disks=(), *, accelerator="kvm:tcg"):
    stage = "ONIE installation" if installing else "installed SONiC guest"
    print(f"VS disk: starting {stage} with QEMU accel={accelerator}", flush=True)
    command = [
        "-L", str(args.qemu_data),
        "-machine", "q35,smm=on,accel=" + accelerator, "-m", str(args.guest_memory_mib),
        # The AMD64 SymCrypt runtime uses SSSE3, including during first-boot
        # SSH key generation. QEMU's default qemu64 CPU omits this feature.
        "-cpu", "qemu64,+ssse3",
        "-display", "none", "-monitor", "none", "-serial", "stdio",
        "-device", "virtio-net,netdev=onie",
        "-netdev", "user,id=onie,restrict=on",
    ]
    command.extend(virtio_disk(disk, "qcow2", "sonic-disk"))
    if nvram:
        command.extend([
            "-drive", drive(args.qemu_data / "edk2-x86_64-secure-code.fd", "format=raw,if=pflash,readonly=on"),
            "-drive", drive(nvram, "format=raw,if=pflash"),
        ])
    if installing:
        command.extend([
            "-boot", "order=cd,once=d", "-cdrom", str(args.recovery),
        ])
        command.extend(virtio_disk(args.installer_media, "raw", "onie-media", readonly=True))
        command.extend(scratch_disks)
    console = pexpect.spawn(
        str(args.qemu), command, encoding="utf-8", codec_errors="replace",
        echo=False, timeout=3600 if installing else 1800,
    )
    console.linesep = "\r"
    console.logfile_read = sys.stdout
    try:
        yield console
    finally:
        # ONIE has rebooted before installation returns. Allow QEMU to flush
        # the disk and firmware state before inspecting them or booting again.
        if console.isalive():
            console.kill(signal.SIGTERM)
            deadline = time.monotonic() + 30
            while console.isalive() and time.monotonic() < deadline:
                time.sleep(0.1)
        console.close(force=True)


def checked_command(console, command):
    """Read the shell's actual status; the echoed command cannot match the marker."""
    console.logfile_read = sys.stdout
    console.sendline(f"{command}; printf '\\nVS-DISK-%s:%d\\n' STATUS \"$?\"")
    console.expect(r"\nVS-DISK-STATUS:([0-9]+)\r*\n")
    return int(console.match[1])


def require_command(console, command):
    status = checked_command(console, command)
    if status:
        raise RuntimeError(f"VM command failed with status {status}: {command}")


def verify_routing_image(console, *, require_bundle=False):
    """Wait for the installed Docker store, then check its configured FRR image."""
    # The T0 runner installs a Make image configured with DOCKER_LOAD_ON_BOOT=y.
    # Missing inventory on that lane must fail the receipt/identity check.
    bundle = require_bundle or checked_command(console, BOOT_BUNDLE) == 0
    # A cold boot bundle took over 14 minutes to import under QEMU TCG.
    # The daemon accepts requests during ExecStartPost, before tags are ready.
    deadline = time.monotonic() + (3600 if bundle else 600)
    probe = DOCKER_START_STATE if bundle else ROUTING_IMAGE
    while True:
        status = checked_command(console, probe)
        if status == 0:
            if not bundle or checked_command(console, VERIFIED_ROUTING_IMAGE) == 0:
                return
            break
        if (bundle and status != 75) or time.monotonic() >= deadline:
            break
        time.sleep(15)

    for diagnostic in (
        "systemctl show docker.service -p ActiveState -p SubState -p Result",
        "sudo -n journalctl -b -u docker.service -n 25 --no-pager",
        f"sudo -n ls -lh /var/lib/docker/sonic-images.tar.gz {RECEIPT}",
        "df -h /var/lib/docker",
    ):
        checked_command(console, diagnostic)
    raise RuntimeError("VS guest failed to load or verify the installed FRR image")


def install_onie_media(console):
    """Stage the configured installer on disk and provide swap for SONiC's extraction tmpfs."""
    # Verify QEMU's serials before formatting either disposable device. The
    # output disk (/dev/vda) and read-only installer medium are separate.
    for device, serial in (("vdb", "onie-media"), ("vdc", "onie-staging"), ("vdd", "onie-swap")):
        require_command(console, f'test "$(cat /sys/block/{device}/serial)" = {serial}')
    for command in (
        "mkfs.ext2 -q -F -m 0 /dev/vdc",
        "mount -t ext2 /dev/vdc /var/tmp",
        "mkswap /dev/vdd && swapon /dev/vdd",
        "mkdir -p /mnt/onie-media && mount -t ext2 -o ro /dev/vdb /mnt/onie-media",
    ):
        require_command(console, command)
    # The file:// handler stages /var/tmp/installer, verifies the image type
    # and reboots on success. Its script can return zero even on failure, so
    # require ONIE's install-success message before accepting the reboot.
    url = "file:///mnt/onie-media/onie-installer.bin"
    console.sendline(f"onie-nos-install {url}; printf '\\nVS-ONIE-%s\\n' RETURNED")
    if console.expect([r"ONIE: NOS install successful: " + re.escape(url), r"\nVS-ONIE-RETURNED\r*\n"]):
        raise RuntimeError("ONIE returned before reporting a successful SONiC install")


def report_duration(stage, started):
    print(f"VS disk: {stage} took {time.monotonic() - started:.1f}s", flush=True)


def verify_disk(args, disk, scratch, username, password, *, accelerator="kvm:tcg"):
    """Boot writable scratch copies; first boot must not mutate the published disk or NVRAM."""
    overlay = scratch / "check.qcow2"
    subprocess.run([args.qemu_img, "create", "-q", "-f", "qcow2", "-F", "qcow2",
                    "-b", disk.resolve(), overlay], check=True)
    nvram = None
    if args.uefi_vars:
        nvram = scratch / "check-vars.fd"
        shutil.copyfile(args.uefi_vars, nvram)
    boot_start = time.monotonic()
    with guest(args, overlay, nvram, installing=False, accelerator=accelerator) as console:
        # check_boot pauses serial logging while sending credentials. Keep the
        # authentication buffer out of errors while preserving kernel boot logs.
        try:
            check_boot(console, username, password, run_command=require_command, commands=())
            report_duration("SONiC boot to guest login", boot_start)
            for command in ("uptime", "mountpoint -q /host", "test -s /etc/sonic/sonic_version.yml",
                            "grep -Eq '^[0-9a-f]{32}$' /etc/machine-id", 'test -d "/lib/modules/$(uname -r)"'):
                require_command(console, command)
            docker_start = time.monotonic()
            verify_routing_image(console, require_bundle=args.probe_kvm)
            report_duration("Docker readiness and FRR verification", docker_start)
            require_command(console, "sync")
        except (pexpect.TIMEOUT, pexpect.EOF):
            raise RuntimeError("VS guest did not complete its login and CLI checks") from None
        require_command(console, f"grep -Fxq onie_platform={args.platform} /host/machine.conf")
        require_command(console, f"grep -Fxq NUM_ASIC={args.asics} /usr/share/sonic/device/{args.platform}/asic.conf")
        require_command(console, ("test -d" if args.uefi_vars else "test ! -d") + " /sys/firmware/efi")


def build_disk(args):
    accelerator = probe_kvm(args) if args.probe_kvm else "kvm:tcg"
    username = setting(args.config, "DEFAULT_USERNAME")
    password = setting(args.config, "DEFAULT_PASSWORD")
    disk_gib = int(setting(args.image_config, "KVM_IMAGE_DISK_SIZE"))
    with tempfile.TemporaryDirectory(dir=args.output.parent) as scratch:
        disk = Path(scratch) / "sonic.qcow2"
        subprocess.run([args.qemu_img, "create", "-f", "qcow2", disk, f"{disk_gib}G"], check=True)
        if args.uefi_vars:
            shutil.copyfile(args.qemu_data / "edk2-i386-vars.fd", args.uefi_vars)
        staging = onie_scratch_disks(Path(scratch), args.installer_media)
        install_start = time.monotonic()
        with guest(args, disk, args.uefi_vars, installing=True, scratch_disks=staging, accelerator=accelerator) as console:
            install_from_onie(console, install_in_rescue=install_onie_media)
        report_duration("ONIE boot and installation", install_start)
        verify_disk(args, disk, Path(scratch), username, password, accelerator=accelerator)
        subprocess.run([args.qemu_img, "check", "-f", "qcow2", disk], check=True)
        compression_start = time.monotonic()
        with args.output.open("wb") as compressed:
            subprocess.run([args.pigz, "-n", "-c", disk], stdout=compressed, check=True)
        report_duration("QCOW2 compression", compression_start)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    stages = parser.add_subparsers(dest="stage", required=True)
    media = stages.add_parser("media")
    for name in ("installer", "mke2fs", "output"):
        media.add_argument("--" + name, required=True, type=Path)
    disk = stages.add_parser("disk")
    for name in ("qemu", "qemu-img", "qemu-data", "installer-media", "recovery", "config", "image-config", "pigz", "output"):
        disk.add_argument("--" + name, required=True, type=Path)
    disk.add_argument("--guest-memory-mib", type=int, required=True)
    disk.add_argument("--platform", required=True)
    disk.add_argument("--asics", required=True, type=int, choices=(1, 4, 6))
    disk.add_argument("--uefi-vars", type=Path)
    disk.add_argument("--probe-kvm", action="store_true",
                      help="Choose KVM or TCG once for both T0 boots and verify the Make installer's Docker bundle")
    args = parser.parse_args()
    if args.stage == "media":
        prepare_media(args)
    else:
        build_disk(args)


if __name__ == "__main__":
    main()

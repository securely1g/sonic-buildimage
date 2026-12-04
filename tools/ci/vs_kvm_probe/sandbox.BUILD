load(":sandbox.bzl", "kvm_probe")
kvm_probe(
    name = "probe",
    script = "probe.py",
    emulator = "bin/qemu-system-x86_64",
    bios = "share/qemu/bios.bin",
    firmware = glob(["share/qemu/**"]),
)

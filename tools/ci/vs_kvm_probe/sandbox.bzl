def _impl(ctx):
    out = ctx.actions.declare_file("result.txt")
    ctx.actions.run_shell(
        inputs = [ctx.file.script, ctx.file.emulator] + ctx.files.firmware,
        outputs = [out],
        arguments = [ctx.file.script.path, ctx.file.emulator.path, ctx.file.bios.dirname, out.path],
        command = '/usr/bin/python3 "$1" "$2" "$3" > "$4"',
        execution_requirements = {"no-remote": "1", "no-cache": "1"},
        mnemonic = "VsKvmProbe",
    )
    return [DefaultInfo(files = depset([out]))]

kvm_probe = rule(
    implementation = _impl,
    attrs = {
        "script": attr.label(allow_single_file = True),
        "emulator": attr.label(allow_single_file = True),
        "bios": attr.label(allow_single_file = True),
        "firmware": attr.label_list(allow_files = True),
    },
)

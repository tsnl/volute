"""Bazel rules for Volute.

The compiler writes a program's LLVM IR, its C wrappers and its C header; the C
toolchain builds them. That toolchain must be LLVM-based: it compiles the IR.
"""

load("@rules_cc//cc:action_names.bzl", "ACTION_NAMES")
load("@rules_cc//cc:defs.bzl", "cc_binary", "cc_library")
load("@rules_cc//cc:find_cc_toolchain.bzl", "find_cc_toolchain", "use_cc_toolchain")
load("@rules_cc//cc/common:cc_common.bzl", "cc_common")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load("@rules_python//python:defs.bzl", "py_test")

#
# Public API
#

def volute_binary(name, src, entry = "main", deps = [], data = [], **kwargs):
    """An executable that runs `entry`, in the program that `src` begins.

    `deps` are the `volute_library` targets `src` imports from, and the
    `cc_library` targets that define its externs. `src` imports from no other
    package. `data` are the files `src` reads with `include_str` and
    `include_bytes`.
    """
    _volute_program(name, src, entry, deps, data, kwargs)

def volute_cc_library(name, src, entry = "main", deps = [], data = [], **kwargs):
    """A library that a C program calls `entry` through, in the program that `src` begins.

    Its header is `<name>_volute.h`, which declares `volute_main`, and
    `volute_main_result_drop` where the result is one to let go of. A program
    links one such library. `deps` and `data` are as `volute_binary`'s.
    """
    compiled = _volute_compiled(name, src, entry, deps, data, kwargs)
    native.filegroup(
        name = name + "_header",
        srcs = [compiled],
        output_group = "header",
        tags = kwargs.get("tags", []),
        testonly = kwargs.get("testonly", False),
        visibility = ["//visibility:private"],
    )
    cc_library(
        name = name,
        srcs = [compiled],
        hdrs = [":" + name + "_header"],
        copts = ["-std=c11", "-fexceptions"],
        deps = deps + [Label("//src/volute/runtime")],
        **kwargs
    )

def volute_test(name, src, out = None, entry = "main", deps = [], data = [], args = [], **kwargs):
    """A test that runs a program like `volute_binary`'s and checks how it ends.

    Args:
      name: the test.
      src: the `.volute` file that begins the program.
      out: a file holding exactly what the program must print, with nothing on
        stderr (where the runtime reports a leak) and exit status 0. Without
        it, the program must fail: trap or exit non-zero.
      entry: the function the program runs.
      deps: as `volute_binary`'s.
      data: as `volute_binary`'s.
      args: what the program is given after its own name. Bazel splits them as
        it splits a test's `args`, as a shell does: `"'two words'"` is one.
      **kwargs: what every test takes, such as `tags`.
    """
    program = name + "_program"
    _volute_program(program, src, entry, deps, data, {"testonly": True, "tags": kwargs.get("tags", [])})
    runner = Label("//bazel:run_program.py")
    py_test(
        name = name,
        size = "small",
        srcs = [runner],
        main = runner,
        args = ["$(rootpath :%s)" % program, "$(rootpath %s)" % out if out else "--fails"] + args,
        data = [":" + program] + ([out] if out else []),
        **kwargs
    )

def volute_error_test(name, src, error, deps = [], data = [], **kwargs):
    """A test that compiles a program like `volute_binary`'s when it runs.

    It passes where the compiler stops with the error `error`, such as
    `missing-field`: a program that a `volute_test` runs must compile, or its
    build fails. `deps` and `data` are as `volute_binary`'s, and `**kwargs`
    what every test takes.
    """
    command = name + "_command"
    _volute_command(
        name = command,
        src = src,
        deps = deps,
        data = data,
        testonly = True,
        tags = kwargs.get("tags", []),
        visibility = ["//visibility:private"],
    )
    runner = Label("//bazel:compile_error.py")
    py_test(
        name = name,
        size = "small",
        srcs = [runner],
        main = runner,
        args = ["$(rootpath :%s)" % command, error],
        data = [":" + command],
        deps = [Label("//src/volute")],
        **kwargs
    )

#
# Libraries
#

VoluteInfo = provider(
    doc = "A package, with those it reaches through what it imports.",
    fields = {
        "name": "the package's name: its modules are that name, and every name under it",
        "packages": "depset of each package reached and this one: its name, the directory of its modules, and the names of the packages it imports from",
        "srcs": "depset of their `.volute` modules and `include_str` files",
    },
)

def _volute_library_impl(ctx):
    libraries = _volute_libraries(ctx.attr.deps)
    root = "/".join([part for part in (ctx.label.workspace_root, ctx.label.package, "src") if part])
    package = (ctx.label.name, root) + tuple([library.name for library in libraries])
    return [
        DefaultInfo(files = depset(ctx.files.srcs)),
        VoluteInfo(
            name = ctx.label.name,
            packages = depset([package], transitive = [library.packages for library in libraries]),
            srcs = depset(ctx.files.srcs, transitive = [library.srcs for library in libraries]),
        ),
        cc_common.merge_cc_infos(cc_infos = [dep[CcInfo] for dep in ctx.attr.deps if CcInfo in dep]),
    ]

volute_library = rule(
    implementation = _volute_library_impl,
    doc = """A package: the module of the target's name and every module under that name.

    They are `src/<name>.volute` and the files under `src/<name>/`, beside the
    BUILD file. The compiler lets them import from one another, from the
    standard library and from the `volute_library` targets in `deps`, and from
    nothing else.
    """,
    attrs = {
        "srcs": attr.label_list(
            allow_files = True,
            doc = "`.volute` modules, and the files they read with `include_str` and `include_bytes`.",
        ),
        "deps": attr.label_list(
            providers = [[VoluteInfo], [CcInfo]],
            doc = "The `volute_library` targets these modules import from, and the `cc_library` targets that define their externs.",
        ),
    },
    provides = [VoluteInfo, CcInfo],
)

def _volute_libraries(deps):
    return [dep[VoluteInfo] for dep in deps if VoluteInfo in dep]

#
# Programs
#

def _volute_program(name, src, entry, deps, data, kwargs):
    cc_binary(
        name = name,
        srcs = [_volute_compiled(name, src, entry, deps, data, kwargs)],
        copts = ["-std=c11", "-fexceptions"],
        deps = deps + [Label("//src/volute/runtime:main")],
        **kwargs
    )

def _volute_compiled(name, src, entry, deps, data, kwargs):
    """The label of what the compiler and the C toolchain make of a program."""
    _volute_compile(
        name = name + "_volute",
        src = src,
        entry = entry,
        deps = deps,
        data = data,
        tags = kwargs.get("tags", []),
        testonly = kwargs.get("testonly", False),
        visibility = ["//visibility:private"],
    )
    return ":" + name + "_volute"

def _volute_compile_impl(ctx):
    outputs = {
        suffix: ctx.actions.declare_file(ctx.label.name + suffix)
        for suffix in (".ast", ".ll", "_ffi.c", ".h")
    }
    args, inputs = _compile_command(ctx)
    args.add("-o", outputs[".ll"].path.removesuffix(".ll"))
    ctx.actions.run(
        executable = ctx.executable._compiler,
        arguments = [args],
        inputs = inputs,
        outputs = outputs.values(),
        mnemonic = "VoluteCompile",
        progress_message = "Compiling Volute %{label}",
    )
    obj = _compile_llvm_ir(ctx, outputs[".ll"])
    return [
        DefaultInfo(files = depset([obj, outputs["_ffi.c"], outputs[".h"]])),
        OutputGroupInfo(
            ast = depset([outputs[".ast"]]),
            ll = depset([outputs[".ll"]]),
            header = depset([outputs[".h"]]),
        ),
    ]

def _volute_command_impl(ctx):
    """The command line that compiles the program, one argument on each
    line, among the files that it reads."""
    args, inputs = _compile_command(ctx)
    args.set_param_file_format("multiline")
    command = ctx.actions.declare_file(ctx.label.name + ".args")
    ctx.actions.write(command, args)
    return [DefaultInfo(files = depset([command]), runfiles = ctx.runfiles(transitive_files = inputs))]

def _compile_command(ctx):
    """The arguments of `volutec` that compile the program `src` begins, but
    for where it writes, and the files that it reads."""
    libraries = _volute_libraries(ctx.attr.deps)
    args = ctx.actions.args()
    args.add("compile", ctx.file.src)
    args.add("--entry", ctx.attr.entry)
    args.add("--target", _target_triple(ctx))
    args.add_all([library.name for library in libraries], before_each = "--dependency")
    args.add_all(
        depset(transitive = [library.packages for library in libraries]),
        map_each = _package_arguments,
    )
    inputs = depset(
        [ctx.file.src] + ctx.files.data,
        transitive = [library.srcs for library in libraries],
    )
    return args, inputs

def _package_arguments(package):
    return ["--package"] + list(package)

def _compile_llvm_ir(ctx, ll):
    """Compile LLVM IR as the C toolchain compiles C, with the same flags."""
    obj = ctx.actions.declare_file(ctx.label.name + ".o")
    cc_toolchain = find_cc_toolchain(ctx)
    features = cc_common.configure_features(
        ctx = ctx,
        cc_toolchain = cc_toolchain,
        requested_features = ctx.features,
        unsupported_features = ctx.disabled_features,
    )
    opt_flags = (
        ["-O3"]
        if cc_common.is_enabled(feature_configuration = features, feature_name = "opt")
        else []
    )
    variables = cc_common.create_compile_variables(
        feature_configuration = features,
        cc_toolchain = cc_toolchain,
        user_compile_flags = ctx.fragments.cpp.copts + opt_flags + [
            "-Wno-override-module",
            "-Wno-unused-command-line-argument",
            # The register allocator of an optimized build, at every level.
            # The fast one that -O0 would use reloads a spilled value between
            # a call and the stack adjustment after it. On aarch64 it reads
            # that value from a stack pointer the `tailcc` callee has just
            # moved, by popping the arguments it was passed on the stack.
            "-mllvm",
            "-optimize-regalloc",
        ] + _TARGET_LLVM_FLAGS.get(_target_triple(ctx), []),
        source_file = ll.path,
        output_file = obj.path,
    )
    ctx.actions.run(
        executable = cc_common.get_tool_for_action(
            feature_configuration = features,
            action_name = ACTION_NAMES.c_compile,
        ),
        arguments = cc_common.get_memory_inefficient_command_line(
            feature_configuration = features,
            action_name = ACTION_NAMES.c_compile,
            variables = variables,
        ),
        env = cc_common.get_environment_variables(
            feature_configuration = features,
            action_name = ACTION_NAMES.c_compile,
            variables = variables,
        ),
        inputs = depset([ll], transitive = [cc_toolchain.all_files]),
        outputs = [obj],
        mnemonic = "VoluteLlvmIr",
        progress_message = "Compiling the LLVM IR of %{label}",
    )
    return obj

def _target_triple(ctx):
    return _TRIPLES[_platform_value(ctx, ctx.attr._os)].format(cpu = _platform_value(ctx, ctx.attr._cpu))

def _platform_value(ctx, constraints):
    for constraint, value in constraints.items():
        if ctx.target_platform_has_constraint(constraint[platform_common.ConstraintValueInfo]):
            return value
    fail("Volute builds for Linux, macOS and Windows, on x86_64 and aarch64")

_TRIPLES = {
    "linux": "{cpu}-unknown-linux-gnu",
    "macos": "{cpu}-apple-darwin",
    "windows": "{cpu}-w64-windows-gnu",
}

# What a target's LLVM IR is also compiled with.
_TARGET_LLVM_FLAGS = {
    # The epilogues of two paths through a function are not merged. Where they
    # are, one jumps into the other's before its `.seh_endepilogue`, which the
    # assembler refuses: LLVM merges them where a `tailcc` callee has popped
    # its arguments, and the caller moves its stack pointer back after it.
    "x86_64-w64-windows-gnu": ["-mllvm", "-enable-tail-merge=false"],
} | {
    # The register allocator that splits no value's live range. LLVM's greedy
    # one may put a reload between a call and the stack adjustment after it,
    # where a `tailcc` callee has popped its stack arguments; AArch64 then
    # reads the slot from a stack pointer that many bytes too high. x86 counts
    # that pop, and AArch64 does not (llvm/llvm-project#247777).
    triple.format(cpu = "aarch64"): ["-mllvm", "-regalloc=basic"]
    for triple in _TRIPLES.values()
}

# What a program is: the file that begins it, the function it runs, and what
# it reads; and the target it is compiled for.
_PROGRAM_ATTRS = {
    "src": attr.label(mandatory = True, allow_single_file = [".volute"]),
    "entry": attr.string(default = "main"),
    "deps": attr.label_list(providers = [[VoluteInfo], [CcInfo]]),
    "data": attr.label_list(allow_files = True),
    "_os": attr.label_keyed_string_dict(default = {
        "@platforms//os:linux": "linux",
        "@platforms//os:macos": "macos",
        "@platforms//os:windows": "windows",
    }),
    "_cpu": attr.label_keyed_string_dict(default = {
        "@platforms//cpu:x86_64": "x86_64",
        "@platforms//cpu:aarch64": "aarch64",
    }),
}

_volute_compile = rule(
    implementation = _volute_compile_impl,
    attrs = dict(
        _PROGRAM_ATTRS,
        _compiler = attr.label(
            default = Label("//src/volute:volutec"),
            executable = True,
            cfg = "exec",
        ),
    ),
    toolchains = use_cc_toolchain(),
    fragments = ["cpp"],
)

_volute_command = rule(
    implementation = _volute_command_impl,
    attrs = _PROGRAM_ATTRS,
)

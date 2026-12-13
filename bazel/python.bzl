"""The compiler, run by the Python environment that `make sync` makes in `.venv`."""

def _volute_python_impl(repository_ctx):
    python = repository_ctx.workspace_root.get_child(".venv", "bin", "python")
    if not python.exists:
        fail("Bazel runs the Volute compiler with the Python in .venv: run `make sync` first.")
    repository_ctx.file(
        "volutec",
        content = "#!{}\nfrom volute.cli import main\n\nmain()\n".format(python),
        executable = True,
    )
    repository_ctx.file("BUILD.bazel", content = 'exports_files(["volutec"])\n')

volute_python = repository_rule(
    implementation = _volute_python_impl,
    local = True,
)

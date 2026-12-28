# Baton worker image for drift-lang

`Dockerfile` adds what a Baton worker needs to build and test this repository
on top of a Baton worker base image (which carries the agent CLI and Baton's
harness):

- Debian clang 19 (`clang`) and clang 23 from apt.llvm.org, with lld, LLVM
  tools and the ASAN/UBSAN runtimes; zlib, libdw, libunwind, libelf
  development files; valgrind (memcheck lane);
- CPython 3.15.3 from python-build-standalone (the build the `driftc` scie
  bundles), sha256-pinned;
- a venv at `/opt/drift-venv` from this repository's `requirements.txt`
  (pex pinned there), and a warmed `PEX_ROOT` so the gate's deploy builds reuse
  the CPython build and wheels.

Every Job's code and gate (`tools/baton/verify.sh`) run inside this image.

## Concurrency inside a worker

The gate uses the container's resource limits directly. It needs no flocker
mount or image installation. On the 2026-12-28 worker, `/home/sl/opt/flocker`
was absent, `/sys/fs/cgroup/cpu.max` read `200000 100000` (two CPUs), and
`memory.max` read `4294967296` (4 GiB). With no override, `tools/pytest_jobs.py`
returned 2. After building runtime libraries, `verify.sh` started one pytest
invocation with two xdist workers. The gate runs no host test plans and has
no shared host pool directory.

This decision covers the gate only. Running `drift_test_run.py` or the full
`just deps-check` inside a container still requires an explicit, accessible
`FLOCKER` pin. A warning from `--scope=try` is expected without user systemd.
Runner contract tests supply a fake executable in private scratch space.

## Build

Build one image per provider (`claude`, `codex`) on the base image that
Baton's release provides for that provider (`baton-v12-worker:<provider>-<id>`;
the instance's `state/worker-images.json` records the current reference under
`providers.<provider>.reference`). The build context is this folder plus the
repository's `requirements.txt`:

```sh
ctx=$(mktemp -d)
cp tools/baton/worker-image/Dockerfile requirements.txt "$ctx"/
docker build --build-arg BASE=<base image reference> \
	--build-arg REQ_COMMIT=$(git rev-parse --short=8 HEAD) \
	-t drift-lang-<provider>:<n> "$ctx"
```

Then point the workers at the new image with Baton's `pool upgrade-image`
(stop the instance first; see Baton's documentation for the arguments) and
check it with `pool check`.

Rebuild when Baton's base image changes (a Baton upgrade), when
`requirements.txt` changes, or when the native toolchain pins above change.

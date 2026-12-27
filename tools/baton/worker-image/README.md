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

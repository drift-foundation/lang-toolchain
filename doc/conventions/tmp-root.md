# `DRIFT_TMP_ROOT` — janitor-safe session scratch

## Invariant

> Keep session scratch together under `$DRIFT_TMP_ROOT`. On the host,
> each team owns its own subtree of `/tmp`. Never create loose files or
> session directories at the top of `/tmp`.

The host's `/tmp` is a 20 GiB tmpfs. A process killed by SIGKILL or the
OOM killer cannot run cleanup hooks. A session directory gives the host
cleaner and the Drift janitor a unit they can reclaim.

## Namespace

An explicit nonempty `DRIFT_TMP_ROOT` always wins. The helper creates
that directory if needed and uses it verbatim. Otherwise `session_root()`
creates a fresh directory and exports its path as `DRIFT_TMP_ROOT` for
child processes. The first applicable row wins.

| Condition | Session directory |
|---|---|
| Repo gate supplies `base=<repo>/build/tmp` | `<repo>/build/tmp/session-$PID-$timestamp` |
| No base, caller sets a team `TMPDIR` | `$TMPDIR/drift-session-$PID-$timestamp` |
| No base, `TMPDIR` unset, empty or plain `/tmp` | `/tmp/drift/ttl/1d/session-$PID-$timestamp` |

Repo gates (root `conftest.py`, e2e runners and `tools/deps_check.py`)
use disk-backed `build/tmp` because full-suite compiler output can
exhaust tmpfs. Test entrypoints delete their own root after a clean run.
A failed run or `DRIFT_KEEP_TMP=1` keeps it and prints its path to stderr
when Python can run the exit handler. A caller-supplied root stays under
the caller's control. Host TTL cleanup still applies to retained scratch.

Native compiler steps set `TMPDIR` to the absolute session root while
clang runs. This covers both the object produced during a combined
compile and link and temporary assembly from preprocessing runtime
sources. Timed `drift build` and `drift deploy` commands share their
session with child compilers. These tools restore the previous environment
and remove any empty session directory they created. They leave
caller-owned roots and nonempty directories in place.

## Rules

1. Any `/tmp` path a Drift process writes **must** be under
   `$DRIFT_TMP_ROOT`. Pass `dir=session_root()` to
   `tempfile.TemporaryDirectory` / `mkdtemp` / `mkstemp`, or use the
   `drift_*` wrappers (below).
2. Use an explicit `dir=session_root()` even under pytest. The top-level
   `conftest.py` pins `tempfile.tempdir` and sets `TMPDIR` if absent.
3. Pytest tests should keep using `tmp_path` / `tmp_path_factory`. The
   `conftest.py` sets `PYTEST_DEBUG_TEMPROOT=$DRIFT_TMP_ROOT/pytest`
   so these land inside the Drift namespace automatically.
4. Hard-coded `/tmp/foo` paths are forbidden. Use `session_root()`.
5. Repo-local build dirs (`build/tests/...`) are fine as-is — they
   are not the tmpfs concern this convention targets.
6. Long-lived artifacts (post-mortem dumps, profiling output worth
   keeping) belong in the repo (`work/`, `build/`), not under
   `$DRIFT_TMP_ROOT`.

## Python helper (`lang/test_support/drift_tmp.py`)

```python
from lang.test_support.drift_tmp import (
    session_root,    # -> Path
    drift_tempdir,   # context manager wrapping TemporaryDirectory(dir=...)
    drift_mkdtemp,   # mkdtemp(dir=...) — caller owns cleanup
    drift_mkstemp,   # mkstemp(dir=...)
)
```

Pytest tests should keep using `tmp_path` / `tmp_path_factory` — the
top-level `conftest.py` sets `PYTEST_DEBUG_TEMPROOT=$DRIFT_TMP_ROOT/pytest`
and `tempfile.tempdir = session_root()` so these land inside the
Drift namespace automatically.  Non-pytest tooling (deploy steps, ad
hoc CLIs) MUST use the explicit `dir=session_root()` form — conftest.py
does not run for those.

## Drift helper (`std.env.drift_tmp_path`)

Compiled Drift programs do NOT inherit Python's `tempfile.tempdir` or
pytest's `PYTEST_DEBUG_TEMPROOT` — those redirections live in the
Python harness, not in the compiled binary.  Drift code that needs
scratch storage must get its path from the helper:

```drift
import std.env as env;
import std.io as io;

pub fn main() nothrow -> Int {
    val path = env.drift_tmp_path("my_test_output.bin");
    val w = io.file_builder(path).read(false).write(true)...
    ...
}
```

A compiled program belongs to whoever runs it, so its temp location is
the OS convention: `$TMPDIR` when it is set and non-empty, whatever its
value, else `/tmp`. It never uses `/tmp/drift/`, which is the Drift
team's own folder. Drift's own variables come first:

| Run-time file | First applicable location |
|---|---|
| `env.drift_tmp_path(name)` | `$DRIFT_TMP_ROOT/<name>` (set under pytest, the e2e runner and Drift tooling), `$TMPDIR/<name>`, `/tmp/<name>` |
| `SIGUSR2` liveness dump | `$DRIFT_LIVENESS_JSON_PATH`, `$DRIFT_LIVENESS_DUMP_DIR/<file>`, `$TMPDIR/<file>`, `/tmp/<file>`, where `<file>` is `drift-runtime.<pid>.liveness.json` |

Neither creates the directory. On a team host, set `TMPDIR` to an
existing directory in the team's bucket before launching a program;
without it these files land loose in `/tmp`.

## Static audit

`lang/tests/test_tmp_root_compliance.py` enforces this convention in
CI.  It fails on:

- Any `/tmp/` reference in active source (Python, Drift, shell,
  justfile) — scans full lines, not just quoted substrings, so
  heredocs / embedded shell commands / docstrings are covered.
- `tempfile.mkdtemp()`, `mkstemp()`, `TemporaryDirectory()`, and
  `NamedTemporaryFile()` calls without a `dir=` keyword.
- Any `tempfile.mktemp()` call — forbidden outright (deprecated;
  TOCTOU race between path return and file create, and no `dir=`
  API surface).

There is **no file-level allow-list** — per-line markers are the
only opt-out.  Earlier drafts had a file-level allow-list which was
too coarse: a future real /tmp write inside an "exempt" file would
slip through.  Per-line markers force the contributor to acknowledge
each specific safe literal, and a reviewer can see exactly which
lines are exempted in the diff.

**Per-line opt-out marker** (comment-syntax-agnostic — works in
Python `#`, Drift `//`, shell `#`, etc.):

```
# drift-tmp-root-audit: allow <reason>
// drift-tmp-root-audit: allow <reason>
```

Use **only** for genuinely safe cases:

| Case | Example |
|---|---|
| Documentation / docstring prose | `--manifest /tmp/foo.json` in a README |
| Mock return value, never written | `return Path("/tmp/fake.a")` in a test |
| Path-rejection negative test | `assert raises(ValueError, abs_path="/tmp/x.drift")` |
| The namespace origin itself | `drift_tmp.py`'s default session-root construction |
| The janitor's sweep target | `tools/drift_janitor.sh`'s hard-coded base |

Any other use is a regression.

## Setup for downstream teams

Set `TMPDIR` to your team's TTL bucket before launching Drift tools.
For example, replace `myteam` with your team name.

```bash
export TMPDIR=/tmp/myteam/ttl/4h
```

The host removes a scratch entry when nothing inside it has changed for
its bucket's interval (`15m`, `1h`, `4h` or `1d`). Use
`/tmp/<team>/keeper/` for items that require no TTL. The host-wide
`/tmp/keepers` directory is reserved for flocker locks.

To manage a session explicitly for standalone programs or external
pytest runs, create a fresh directory inside the bucket. An existing
`DRIFT_TMP_ROOT` takes precedence over `TMPDIR`.

```bash
mkdir -p "$TMPDIR"
export DRIFT_TMP_ROOT="$TMPDIR/drift-session-$$-$(date +%s)"
mkdir "$DRIFT_TMP_ROOT" || exit 1
export PYTEST_DEBUG_TEMPROOT="$DRIFT_TMP_ROOT/pytest"
export TMPDIR="$DRIFT_TMP_ROOT"
```

## Janitor

`tools/drift_janitor.sh` previews direct child directories whose mtime
is older than six hours. Use the same `TMPDIR` as the direct tooling
run. In a shared bucket the janitor matches only
`drift-session-<pid>-<stamp>`. With an unset, empty or plain `/tmp`
value it uses `/tmp/drift/ttl/1d`. That bucket and dedicated `--base`
directories also admit `session-<pid>-<stamp>`. Both fields must be
numeric. The janitor ignores symlink entries.

```bash
tools/drift_janitor.sh
tools/drift_janitor.sh --minutes 1440 --apply
tools/drift_janitor.sh --base "$PWD/build/tmp"
```

Use `--base` only for a dedicated directory. To sweep a different shared
bucket, set `TMPDIR` for that command. Check the preview before applying
a sweep. The manual age check uses directory mtime and can include a
running session. Repo gates separately prune week-old, inactive sessions
under their own base at startup.

## Related env vars (unchanged)

- `DRIFT_CACHE_DIR` — persistent package cache (`~/.cache/drift/`).
- `DRIFT_RUNTIME_LIB_CACHE_DIR` — persistent runtime archive cache.

These are user-scoped and survive across sessions on purpose.
`DRIFT_TMP_ROOT` is the **ephemeral** companion for per-session scratch.

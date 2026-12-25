# Diagnosis: `llvm-dwarfdump --verify` "invalid string offset" on debug-lane binaries

Source commit `9f5ba89a` (driftc 0.40.0, runtime ABI 23), 2026-12-25, Baton worker image: Debian clang 19.1.7
(`/usr/bin/clang`), clang and `llvm-dwarfdump` 23.1.9 (`/usr/lib/llvm-23/bin`), binutils 2.44 (`ld` = bfd, `ld.gold`),
lld 19 and 23. No gdb or lldb in the image.

## Answer

- **The reported errors are a false positive.** driftc's DWARF is valid, and so is the linked binary's.
- **Cause (Confirmed):** GNU `ld` (bfd) merges string suffixes in `.debug_str`: `"Int"` is stored as the tail of
  `"AtomicInt"`. The offset then points into the middle of a longer string. The LLVM verifier only accepts offsets
  that follow a NUL byte, so it reports each shared suffix.
- **Names are intact (Observed):** all 7033 string-table entries, and all 19 492 name attributes, read the same in the
  suffix-merged binary and in a binary linked without suffix merging.
- **Not specific to Drift (Observed):** a three-line C program built with `clang -g` and bfd gives the same error.
- driftc's own default link already verifies clean wherever `ld.gold` is installed. The errors come from the e2e
  runner and `--linker ld`, which use the system `ld` (bfd on this image), and from hosts without gold.
- **Recommendation (Proposed):** no change to DWARF emission or linking. Reduce Job 00H to one regression test that
  checks debug strings survive the link, and close the finding. Owner decisions are listed in section 6.
- Three separate problems turned up (section 8). The important one: **the gdb test lane runs no cases**, so
  FINDING.md's "gdb tests still pass" is not evidence of anything.

## 1. Reproduction

Setup for all commands, run from the checkout root:

```sh
export DRIFT_TMP_ROOT=$TMPDIR/drift-tmp DRIFT_RUNTIME_LIB_CACHE_DIR=$TMPDIR/rt19 PYTHONPATH=$PWD W=$TMPDIR/w
export DD=/usr/lib/llvm-23/bin/llvm-dwarfdump PY=/opt/drift-venv/bin/python3 S=lang/tests/codegen/e2e/throw_catch_print
mkdir -p $W $DRIFT_TMP_ROOT
```

Unset `DRIFT_RUNTIME_LIB_CACHE_DIR` before running the gate: with it set, `test_pex_deployed_readonly_install_tree`
fails because the deploy step looks for the archives in the default place.

### 1.1 Both compilers: binary, driftc object and every archive member

FINDING.md makes two observations about clang 19 and clang 23: the e2e binary fails, and every runtime archive member
verifies clean. This loop gives each compiler its own build root, archive cache, binary and new extraction directory. A
failed build, a failed extraction or a missing member ends that compiler's pass with a `FAILED` line.

```sh
for v in 19 23; do
(
	die() { echo "clang $v: FAILED: $*"; exit 1; }
	verify() { out=$($DD --verify "$2" 2>&1); rc=$?; echo "$1: rc=$rc $(echo "$out" | grep -E 'occurred|^No errors')"; }
	export PATH=/usr/lib/llvm-$v/bin:$PATH DRIFT_RUNTIME_LIB_CACHE_DIR=$TMPDIR/rt$v DRIFT_DEBUG=1
	echo "=== $(clang --version | head -1)"
	DRIFT_E2E_BUILD_ROOT=$TMPDIR/e2e$v $PY lang/tests/codegen/e2e/runner.py --summarize throw_catch_print || die e2e
	verify "e2e binary" $TMPDIR/e2e$v/throw_catch_print/a.out
	$PY -m lang.driftc.driftc --dev --stdlib-root stdlib $S/main.drift --entry main::main -o $W/tcp$v 2> $W/tcp$v.log || die driftc
	verify "driftc CLI binary (gold)" $W/tcp$v
	verify "driftc object" $W/tcp$v.ir.o
	RT=$DRIFT_RUNTIME_LIB_CACHE_DIR/debug/libdrift_rt_debug_abi23.a
	X=$(mktemp -d $W/members$v.XXXXXX) || die mktemp
	(cd $X && ar x $RT) || die "ar x $RT"
	n=$(ar t $RT | wc -l); m=$(ls $X | wc -l); [ $n -gt 0 ] && [ $n -eq $m ] || die "$n members listed, $m extracted"
	echo "archive $RT: $n members, compiler: $(readelf -p .comment $X/*.o 2>/dev/null | grep -o 'clang version [0-9.]*' | sort | uniq -c)"
	for o in $X/*.o; do verify "  $(basename $o) [debug info: $(readelf -SW $o | grep -c ' \.debug_info ')]" $o; done
)
done
```

Output, from an empty `$TMPDIR` (the runner's summary, both `ok`, left out):

| Checked file | clang 19.1.7 | clang 23.1.9 |
|---|---|---|
| e2e binary (`e2e19/…/a.out`, `e2e23/…/a.out`) | rc 1, `Section contribution contains invalid string offset occurred 1394 time(s)` | rc 1, same line, 1394 |
| driftc CLI binary (`tcp19`, `tcp23`; gold was picked) | rc 0, No errors | rc 0, No errors |
| driftc object (`tcp19.ir.o`, `tcp23.ir.o`) | rc 0, No errors | rc 0, No errors |
| archive (`rt19/debug/…`, `rt23/debug/…`) | 19 listed, 19 extracted; 18 name `clang version 19.1.7` | 19 listed, 19 extracted; 18 name `clang version 23.1.9` |

The compiler names come from the members themselves, so the two archives are really different builds. The nineteenth
member, `drift_context.o`, is assembler and has no compiler name.

| Archive member | Has debug info | clang 19.1.7 | clang 23.1.9 |
|---|---|---|---|
| `lang__compiler_infra__diagnostic_runtime.o` | no | rc 0, No errors | rc 0, No errors |
| `lang__compiler_infra__error_dummy.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__abi_version_stamp.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__alloc_track_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__argv_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__array_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__codec_gzip_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__console_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__env_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__assert_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__atomic_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__drift_context.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__fs_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__io_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__liveness_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__posix__thread_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__random_runtime.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__ryu_d2s.o` | yes | rc 0, No errors | rc 0, No errors |
| `lang__language_runtime__string_runtime.o` | yes | rc 0, No errors | rc 0, No errors |

One error line in full:

```text
error: .debug_str_offsets: contribution 0x6CD0: index 0x4D: invalid string offset *0x6E0C == 0xC8E6, is neither zero nor immediately following a null character
```

### 1.2 What this shows

- **Both observations reproduce with both compilers.** FINDING.md counted 1388 on `b7ef229f`; it is 1394 here. The
  count depends on which names happen to be suffixes of others, so it moves with the stdlib and must not be pinned.
- **FINDING.md's inference is wrong.** It concluded from the clean archive members that the bad DWARF comes from driftc's
  output. driftc's object is clean as well; the errors appear only in the linked file.
- The earlier probe saw errors on every binary because its image had no `ld.gold`
  (`work/finding-llvm-upgrade/PROGRESS.md:3-4`), so driftc used the system `ld`. The current image has gold.

### 1.3 Same objects, different linkers (Observed)

This is the deciding experiment. Only the linker changes; the object and the archive are the clang 19 files from 1.1.

```sh
RT=$TMPDIR/rt19/debug/libdrift_rt_debug_abi23.a; L="-ldw -lunwind -lunwind-x86_64 -lelf -lz"
clang $W/tcp19.ir.o $RT $L -o $W/tcp.bfd
clang -fuse-ld=gold $W/tcp19.ir.o $RT $L -o $W/tcp.gold;   clang -fuse-ld=gold -Wl,-O2 $W/tcp19.ir.o $RT $L -o $W/tcp.goldO2
clang -fuse-ld=lld  $W/tcp19.ir.o $RT $L -o $W/tcp.lld;    clang -fuse-ld=lld  -Wl,-O2 $W/tcp19.ir.o $RT $L -o $W/tcp.lldO2
for b in bfd gold goldO2 lld lldO2; do $DD --verify $W/tcp.$b | grep -E 'occurred|No errors'; readelf -SW $W/tcp.$b | grep ' .debug_str '; done
```

| Linker | Suffix merging | Errors | `.debug_str` size |
|---|---|---|---|
| bfd (also with `-Wl,-O0`) | always | 1394 | `0x196b3` |
| gold, default or `-Wl,-O1` | no | 0 | `0x1aef4` |
| gold `-Wl,-O2` | yes | 1394 | `0x196b3` |
| lld, default (19 and 23) | no | 0 | `0x1aef4` |
| lld `-Wl,-O2` | yes | 1394 | `0x196b3` |

Three unrelated linkers produce the same error count and the same section size exactly when they merge suffixes. The
suffix-merged section is 6209 bytes smaller.

### 1.4 Smallest repro: no Drift at all (Observed)

```sh
printf 'int xval;\nint val;\nint main(void) { return xval + val; }\n' > $W/t.c
clang -g $W/t.c -o $W/t; $DD --verify $W/t | grep -E 'occurred|No errors'                       # 1 error: "val" is stored inside "xval"
clang -g -c $W/t.c -o $W/t.o; $DD --verify $W/t.o | grep -E 'occurred|No errors'                # No errors
clang -g -fuse-ld=lld $W/t.c -o $W/t.lld; $DD --verify $W/t.lld | grep -E 'occurred|No errors'  # No errors
```

`readelf --debug-dump=str $W/t` shows `xval` at offset `0x64` and `val` at `0x65`, one byte into it (the numbers depend
on the path of `$W`). The clang 23 result is the same.

Any Drift program also reproduces it, because the stdlib is compiled in (1392 errors):

```sh
printf 'module main;\n\npub fn main() nothrow -> Int{\n    return 0;\n}\n' > $W/min.drift
DRIFT_DEBUG=1 $PY -m lang.driftc.driftc --dev --stdlib-root stdlib $W/min.drift --entry main::main --linker ld -o $W/min
$DD --verify $W/min | grep occurred
```

## 2. Code paths (Confirmed from code)

Producer:

| Step | Where |
|---|---|
| driftc emits debug metadata with names only; it never writes a string offset or a string section | `lang/codegen/llvm/llvm_codegen.py`: `_ensure_dbg_module_flags` (`:821`, DWARF 5 at `:825`), `_ensure_di_compile_unit` (`:852`), `get_di_subprogram` (`:861`), type entries (`:2203`-`:2461`) |
| clang turns it into `.debug_str` (flags `MS`, 1-byte entries, so linkers may merge strings) and `.debug_str_offsets` with one relocation per entry | `lang/driftc/driftc.py:14573-14592` (`-c -x ir … -g -o <out>.ir.o`) |
| the linker merges `.debug_str` and fills in the offsets | `lang/driftc/driftc.py:14600-14613` |
| linker choice: explicit `--linker`, else gold if installed, else clang's default. `ld` passes no `-fuse-ld`, so it means the system `ld`: bfd on this image, not necessarily elsewhere | `lang/driftc/link_selection.py:86` (`select_linker`), used at `driftc.py:14537-14538` |
| the e2e runner has its own link command with no `-fuse-ld`, so it uses the system `ld` (bfd on this image) | `lang/tests/codegen/e2e/runner.py:324-341` (`_run_ir_with_clang`) |

Consumer that reports the error: `DWARFVerifier::verifyDebugStrOffsets` in LLVM `llvm/lib/DebugInfo/DWARF/DWARFVerifier.cpp`
(`release/23.x`, downloaded for this diagnosis, lines 2309-2338):

```cpp
// check StrOff refers to the start of a string
if (StrOff == 0) continue;
if (StrData.size() <= StrOff) { /* "String offset out of bounds of string section" */ continue; }
if (StrData[StrOff - 1] == '\0') continue;
ErrorCategory.Report("Section contribution contains invalid string offset", …);
```

The out-of-bounds case is a separate category, and it never fires on our binaries.

## 3. Root cause

**Confirmed.** The verifier requires each offset to point at the start of a stored string. Suffix merging breaks that
rule while every offset still names the right NUL-terminated text.

Evidence:

1. The error follows the linker's suffix merging and nothing else (1.3).
2. The flagged entries are shared suffixes: `Int` inside `AtomicInt`, `tag` inside `computed_tag`,
   `Relaxed` inside `MemoryOrder::Relaxed`, `fail` inside `drift_bounds_check_fail`.
3. Resolving every entry of every contribution gives the same text in `tcp.bfd`, `tcp.gold`, `tcp.goldO2`, `tcp.lld` and
   `tcp.lldO2` (16 contributions, 7033 entries; the lld files hold the same tables in another order). driftc's table
   (4600 entries) is also equal to the one in `tcp19.ir.o`. No offset is past the end of the section.
4. The full list of `DW_AT_name`/`DW_AT_linkage_name` values from `$DD --debug-info` has the same md5 for gold and bfd
   (19 492 values; commands below). `llvm-symbolizer` gives the same function, file and line for every Drift function in
   both files.
5. Of the 1394 errors, 892 are in driftc's contribution and 502 in clang's own C runtime objects. With driftc's debug
   info switched off (`--no-debug-info`), 458 remain, all from C code.
6. Upstream agrees. In the [review of LLVM PR 81559](https://lists.llvm.org/pipermail/llvm-commits/Week-of-Mon-20240212/1299460.html)
   the author of this check is quoted: "This assumes no suffix merging - if anyone implements that, then this checking
   should just be removed for the most part". The reviewer adds that the specification only says a string reference
   "must point to some offset inside the string table". (I did not check the DWARF 5 text itself.)

Commands for points 3 and 4, on the files from 1.3. Each loop prints the same checksum for both files:

```sh
for b in gold bfd; do $DD --debug-str-offsets $W/tcp.$b | grep -E '^0x[0-9a-f]+: [0-9a-f]+ "' | sed 's/^[^"]*//' | tee $W/strings.$b | md5sum; wc -l < $W/strings.$b; done
for b in gold bfd; do $DD --debug-info $W/tcp.$b | grep -oE 'DW_AT_(linkage_)?name.*' | md5sum; done
```

FINDING.md's open questions, answered:

- *Which section?* `.debug_str_offsets` entries. Contribution headers and `DW_AT_str_offsets_base` are fine.
- *A DWARF 4/5 mix?* No. Forcing driftc's IR to DWARF 4 moves driftc's names out of the checked table, and the 502
  errors from the C objects remain.
- *driftc's IR or the link?* The link, and the link is correct.

Impact: FINDING.md's inferred impact on debuggers is **not supported**. A consumer that reads a NUL-terminated string at
the offset gets the right name. The remaining cost is that `llvm-dwarfdump --verify` exits 1 on bfd-linked binaries
(ours and everyone else's), so it cannot be used unfiltered as a packaging check.

## 4. Variants (Observed)

"Suffix errors" is the finding's category. "Index errors" is a different one, explained in 8.1. `min` is the empty
program from 1.4 (saved as `$W/min.drift`). Every binary ran with exit code 0.

```sh
# CLI rows; clang 23 rows add PATH=/usr/lib/llvm-23/bin:$PATH DRIFT_RUNTIME_LIB_CACHE_DIR=$TMPDIR/rt23
DRIFT_DEBUG=<1|0> $PY -m lang.driftc.driftc --dev --stdlib-root stdlib <source> --entry main::main -o $W/x <flags in the row>
$W/x; $DD --verify $W/x | grep -E 'occurred|No errors'; $DD --verify $W/x.ir.o | grep -E 'occurred|No errors'
```

| Shape | Linker | Suffix errors | Index errors |
|---|---|---|---|
| `throw_catch_print`, `DRIFT_DEBUG=1`, e2e runner, clang 19 and 23 | bfd | 1394 | 0 |
| same, driftc CLI, default linker, clang 19 and 23 | gold | 0 | 0 |
| same, driftc CLI, `--linker ld`, clang 19 and 23 | bfd | 1394 | 0 |
| `min`, `DRIFT_DEBUG=1`, default | gold | 0 | 0 |
| `min`, `DRIFT_DEBUG=1`, `--linker ld` | bfd | 1392 | 0 |
| `min`, `DRIFT_DEBUG=1 --no-debug-info`, `--linker ld` | bfd | 458 (C runtime only) | 0 |
| `min`, normal lane, `--linker ld` | bfd | 0 (no debug info at all) | 0 |
| `min`, normal lane, `-g` | gold | 0 | 7 (clang 23: 8) |
| `min`, normal lane, `-g --linker ld` | bfd | 724 | 7 |
| `min`, normal lane, `-g --linker ld --sanitize undefined` | bfd | 1252 | 7 |
| `min`, `DRIFT_DEBUG=1 --linker ld --sanitize address`, clang 23 | bfd | 1376 | 0 |
| driftc's `.ir.o` in every row that has one | none | 0 | same as the row |
| C program `t.c`, clang 19 and 23 | bfd | 1 | 0 |
| C program `t.c`, `-gdwarf-4`, or built with gcc 14 | bfd | 0 (no `.debug_str_offsets`) | 0 |

Source shape does not matter: exceptions, closures and so on only change the set of names.

Not run: programs linked against packages (same link command), and ASAN with clang 19, whose runtime library is not in
the image.

## 5. Refactor trigger

Scanned all entries of `doc/refactor_triggers.md` on the source commit. **None fires.** They cover borrow-checker
walkers and spans, `.dmp` encoding, `RawBuffer` writes, implicit moves, String/Arc ownership, FFI handles and local
cleanup registration. None concerns debug info, linking or test runners. No new entry is proposed.

## 6. Proposed patch shape

**Recommended: A.**

| Option | Effect | Assessment |
|---|---|---|
| **A. Regression test only, close as not a driftc defect** | Pins what matters: names survive the link | Smallest. Matches the evidence |
| B. Make bfd output pass the verifier | None for users; larger binaries | Not recommended. bfd 2.44 has no option for it (`-O0` changes nothing). Clearing the merge flags on driftc's object alone still leaves 458 errors, so every runtime and user object would need rewriting |
| C. Have the e2e runner use `link_selection.select_linker` | The FINDING.md command verifies clean where gold is installed | Optional tidiness, not a fix. It makes the runner match production, but re-links the whole e2e corpus with gold and removes the only broad bfd coverage |
| D. Emit DWARF 4 | Hides driftc's share only | Rejected: a downgrade, and the C runtime errors remain |

Files for A: one new file, `lang/tests/driver/test_debug_info_string_offsets.py`. No compiler, runtime, stdlib or
specification change.

Must not change: the DWARF version, the names, the linker choice, `.debug_str` flags, runtime archive flags.

Version: A is test-only, so no `DRIFTC_VERSION` or ABI bump.

Risks and interactions:

- Do not use a bare `llvm-dwarfdump --verify` exit code as a test on a linked binary. It fails on correct bfd output.
- A later default linker change (gold is deprecated upstream) has no effect here if it goes to lld, which does not merge
  suffixes by default. A move to bfd brings the verifier messages back, still harmless.
- The LLVM 23 switch changes nothing for this finding; results are the same with both versions.
- No overlap with the open 0.40/0.41 ownership and naming Jobs: no shared files.

Decisions for the owner:

1. Accept that this is not a LANGUAGE_BUG and drop the `bug` label from 00H (Proposed: yes).
2. Whether 00H also takes 8.1 (`-g` index errors). Without it, 00H is test-only.
3. File 8.3 (gdb lane runs nothing) as its own finding. It should not wait for 00H.

## 7. Regression plan

One new test file. It needs only `readelf`, which comes with the already required binutils. The test below was run
inside an exported copy of this commit with the repository's `conftest.py` active; results follow the code.

| Case | Checks |
|---|---|
| Positive, `--linker ld` and `gold` | driftc's string table in the binary equals the one in `<out>.ir.o` |
| Compile and run | the binary links, runs and exits 0 |
| Negative control | one offset moved by a byte in a copy makes the comparison fail |

The comparison is stronger than the verifier on bfd output. In a separate check, moving one offset by one byte in
`tcp.bfd` left the verifier's report unchanged at 1394, while the text comparison caught it.

Since the current behavior is correct, this test passes before any change. It guards the property; it is not a
failing-first regression.

**Lane audit.** The test always builds debug-lane binaries, but the pytest session is normally in the normal lane. At
session end `conftest.py` (`_scan_sentinels`, `pytest_sessionfinish`) scans every binary under pytest's temp directory and
fails the session if one carries the other lane's marker symbol. Both `prog` and `bad` would. The test therefore drops a
`.drift-lane-audit-skip` file into its own `tmp_path`, as `lang/tests/driver/test_driftc_wrapper_env_modes.py:14-25`
does. Only that directory is skipped; the audit still covers the rest of the session.

```python
"""Debug strings survive the link: driftc's .debug_str_offsets table reads the same in the object and the binary."""
import os, re, shutil, subprocess, sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = "module main;\n\npub fn main() nothrow -> Int{\n\treturn 0;\n}\n"
ENTRY = re.compile(r"^ +(\d+) ([0-9a-f]{8,16})  (.*)$")


def _tables(path: Path) -> list[list[str]]:
	out = subprocess.run(["readelf", "-W", "--debug-dump=str", str(path)], capture_output=True, text=True, errors="surrogateescape", check=True).stdout
	tables: list[list[str]] = []
	# The section order in the dump differs between linkers.
	for line in out.split("Contents of the .debug_str_offsets section:")[1].split("Contents of the ")[0].splitlines():
		if line.strip().startswith("Length:"):
			tables.append([])
		elif (m := ENTRY.match(line)):
			tables[-1].append(m[3])
	return tables


def _section_offset(path: Path, name: str) -> int:
	out = subprocess.run(["readelf", "-SW", str(path)], capture_output=True, text=True, check=True).stdout
	return int(re.search(r"\] " + re.escape(name) + r" +PROGBITS +[0-9a-f]+ ([0-9a-f]+)", out)[1], 16)


@pytest.fixture(autouse=True)
def _opt_out_of_lane_audit(tmp_path: Path) -> None:
	"""These binaries are debug-lane by design, whatever lane the pytest session runs in; keep the session audit off them."""
	(tmp_path / ".drift-lane-audit-skip").write_text("", encoding="utf-8")


@pytest.mark.parametrize("linker", ["ld", "gold"])
def test_debug_strings_survive_link(tmp_path: Path, linker: str) -> None:
	if linker == "gold" and shutil.which("ld.gold") is None:
		pytest.skip("ld.gold not installed")
	src = tmp_path / "main.drift"
	src.write_text(SRC, encoding="utf-8")
	out = tmp_path / "prog"
	env = {k: v for k, v in os.environ.items() if k not in ("DRIFT_MEMCHECK", "DRIFT_MASSIF", "DRIFT_ASAN", "DRIFT_UBSAN")}
	env.update(DRIFT_DEBUG="1", PYTHONPATH=str(ROOT))
	res = subprocess.run([sys.executable, "-m", "lang.driftc.driftc", "--dev", "--stdlib-root", "stdlib", str(src), "--entry", "main::main", "--linker", linker, "-o", str(out)], cwd=ROOT, env=env, capture_output=True, text=True)
	assert res.returncode == 0, res.stderr
	assert subprocess.run([str(out)]).returncode == 0
	(want,) = _tables(Path(f"{out}.ir.o"))
	assert "driftc" in want and "drift_main" in want and len(want) > 100
	linked = _tables(out)
	assert want in linked
	# Control: moving one offset by a byte must be noticed.
	data = bytearray(out.read_bytes())
	before = sum(8 + 4 * len(t) for t in linked[:linked.index(want)])
	at = _section_offset(out, ".debug_str_offsets") + before + 8 + 4 * 50
	data[at:at + 4] = (int.from_bytes(data[at:at + 4], "little") + 1).to_bytes(4, "little")
	bad = tmp_path / "bad"
	bad.write_bytes(data)
	assert want not in _tables(bad)
```

Command, with repository hooks on:

```sh
USER=$(id -un) DRIFT_TMP_ROOT=$TMPDIR/hooks PYTHONPATH=. $PY -m pytest -v lang/tests/driver/test_debug_info_string_offsets.py; echo "exit $?"
```

`USER` matters: the audit looks in `pytest-of-$USER`, and the worker environment does not set it. Without it the audit
prints "no audit roots present" and checks nothing, so a pass proves nothing about the marker.

Observed in the exported copy (`git archive 9f5ba89a`, the test added at that path, a new `DRIFT_TMP_ROOT` per run):

| Session | Tests | Audit | Exit |
|---|---|---|---|
| normal lane, test as above | 2 passed (55.5 s) | 1 root walked, 0 binaries scanned | 0 |
| normal lane, marker fixture removed (control) | 2 passed | `leaks=4 … FAIL`: `prog` and `bad` of both cases | **1** |
| `DRIFT_DEBUG=1`, test as above | 2 passed (53.2 s) | 1 root walked, 0 binaries scanned | 0 |

Memcheck/ASAN: not applicable, no memory behavior is involved. In-tree code rejected by the change: none; nothing in the
language changes.

## 8. Other problems found (separate from this finding)

### 8.1 `-g` in the normal lane leaves names out of `.debug_names`

Observed: with `-O2`, driftc's object itself fails the verifier with `Name Index DIE entry missing name occurred 7
time(s)` (8 with clang 23). The missing entries are types that LLVM invents while optimizing (`DW_ATE_unsigned_8`,
`DW_ATE_signed_64`, …). `-O1` fails too; `-O0` is clean.

Confirmed: this is an LLVM bug, not a driftc one. C code compiled with `clang -O2 -g -gpubnames` gives the same error
with both versions. Ordinary C avoids it because clang writes `nameTableKind: None` on its compile unit. driftc's
`DICompileUnit` (`llvm_codegen.py:857`) omits that field, so LLVM emits the index.

Proposed: add `nameTableKind: None` there. Tested by editing the IR text: the `-O2` object and its gold link verify
clean, and the object shrinks by about 81 KB. Impact today is negligible (nobody looks up those names), but the index is
also partial, since the C objects have none. It changes `-g` output, so by the version rule it needs a minor-version
entry (0.41). Open: no lldb here to confirm it is unaffected by losing the index.

### 8.2 `--gdb-index` has no useful effect

Observed: driftc passes `-Wl,--gdb-index` with gold (`driftc.py:14539`), and the resulting `.gdb_index` has a symbol table
of size 0. gold gives the same empty table for the C program with clang and DWARF 5, but not with DWARF 4 or gcc.

Inferred from gdb's current source (`gdb/dwarf2/read-gdb-index.c`: "Don't use the index if it's empty"): gdb ignores the
index and scans the DWARF, so names still work and only startup time is lost. Not confirmed, as there is no gdb here.

### 8.3 The gdb test lane runs no cases (recommend a finding of its own)

Confirmed: `lang/tests/gdb/runner.py:12` sets `ROOT` with `parents[2]`, which is `<repo>/lang`, not the repo root. The case
directory on line 103 becomes `<repo>/lang/lang/tests/gdb`, which does not exist. The runner then has no cases and
returns 0, so `just lang-gdb-test` passes on every host without starting gdb. Observed by loading the runner: `ROOT`
is `/output/lang` and `main(["--debug"])` returns 0 with no case line printed.

Observed: the only case no longer compiles either.

```sh
$PY -m lang.driftc --debug-info --stdlib-root stdlib lang/tests/gdb/lambda_captures/main.drift -o $W/gdbcase   # rc 1
# error: array literals require Copy element type in v1, then follow-on errors at lines 26, 29 and 30
```

`Point` has a `String` field and is used in an array literal. Whether that rejection is right was not examined. Fixing
the lane means correcting the path and updating the case, which edits existing tests and so needs the owner's agreement.
Until then nothing checks debugger behavior of Drift binaries.

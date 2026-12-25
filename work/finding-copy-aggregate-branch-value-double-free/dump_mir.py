# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Print the MIR of functions (comma-separated names) at two points: as lowered (HIR->MIR output) and final (after overwrite_cleanup).

	PYTHONPATH=. DRIFT_TMP_ROOT=$TMPDIR/drift-tmp /opt/drift-venv/bin/python3 \
		work/finding-copy-aggregate-branch-value-double-free/dump_mir.py main FILE.drift
"""
from __future__ import annotations

import dataclasses
import os
import sys

from lang.driftc import driftc
from lang.driftc.stage2 import match_cleanup_authoring, overwrite_cleanup

WANT, SOURCE = sys.argv[1:3]


def show(stage: str, func, type_table) -> None:
	if func.name not in WANT.split(","):
		return
	print(f"--- {stage}: {func.name}")
	for name, block in func.blocks.items():
		print(f"{name}:")
		for instr in [*block.instructions, block.terminator]:
			parts = []
			for f in dataclasses.fields(instr):
				v = getattr(instr, f.name)
				if f.name in ("span", "loc") or v is None:
					continue
				if f.name == "ty" or f.name.endswith("_ty"):
					v = type_table.get(v).name
				elif f.name == "candidates":
					v = [c[0] for c in v]
				parts.append(f"{f.name}={v}")
			print(f"  {type(instr).__name__}({', '.join(parts)})")


_first, _last = match_cleanup_authoring.author_match_cleanup, overwrite_cleanup.insert_overwrite_cleanup


def first(func, *, type_table):
	show("as lowered", func, type_table)
	return _first(func, type_table=type_table)


def last(func, *, type_table, plan):
	out = _last(func, type_table=type_table, plan=plan)
	show("final", out, type_table)
	return out


match_cleanup_authoring.author_match_cleanup = first
overwrite_cleanup.insert_overwrite_cleanup = last
sys.exit(driftc.main(["--dev", "--stdlib-root", "stdlib", SOURCE, "--entry", "main::main", "--emit-ir", os.path.join(os.environ["TMPDIR"], "dump_mir.ll")]))

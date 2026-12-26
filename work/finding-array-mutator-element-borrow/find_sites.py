#!/usr/bin/env python3
"""List the borrow conflicts that this toolchain reports in Drift source trees.

	find_sites.py TREE... [-- DRIFTC_ARGS...]

Checks (does not build) the `.drift` files of each TREE together with the driftc of this checkout and prints
`file:line:column: message` for every borrow-checker error.  Pass what the tree needs to compile after `--`, for example
`-- --package-root DIR --allow-unsafe`.  A tree that fails before the borrow checker is reported as such: its sites are
unknown, not zero.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str]) -> int:
	split = argv.index("--") if "--" in argv else len(argv)
	trees, extra = argv[:split], argv[split + 1 :]
	if not trees:
		print(__doc__, file=sys.stderr)
		return 2
	incomplete = False
	for tree in trees:
		files = [Path(tree)] if Path(tree).is_file() else sorted(Path(tree).rglob("*.drift"))
		cmd = [sys.executable, "-m", "lang.driftc.driftc", "--stdlib-root", str(ROOT / "stdlib"), *(str(f.resolve()) for f in files), *extra, "--test-build-only", "--json"]
		run = subprocess.run(cmd, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
		try:
			errors = [d for d in json.loads(run.stdout)["diagnostics"] if d["severity"] == "error"]
		except (ValueError, KeyError):
			errors = [{"phase": "driver", "message": (run.stderr.strip().splitlines() or ["no output"])[-1]}] if run.returncode else []
		other = [d for d in errors if d["phase"] != "borrowcheck"]
		sites = [d for d in errors if d["phase"] == "borrowcheck"]
		if other:
			incomplete = True
			print(f"{tree}: NOT CHECKED, {len(other)} errors before the borrow checker, first: {other[0].get('file')}:{other[0].get('line')}: {other[0]['message']}")
		else:
			print(f"{tree}: {len(files)} files, {len(sites)} sites")
		for d in sites:
			print(f"  {d.get('file')}:{d.get('line')}:{d.get('column')}: {d['message']}")
	return 1 if incomplete else 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))

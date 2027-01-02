# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""SIGUSR2 on a running driftc: the Python stack on stderr, and the compile goes on.

Installed by each way to start the front end as a process, before anything
slow is imported: `python -m lang.driftc`, `python -m lang.driftc.driftc` and
`tools/deploy/pex_entry.py`. Not by `driftc.main()`, which tests and tools also
call inside a process whose signals are their own. See doc/liveness.md.
"""
from __future__ import annotations

import faulthandler
import signal
import sys


def install() -> None:
	# faulthandler puts the previous action back when the interpreter exits;
	# with SIG_IGN a signal that arrives then does not change the exit status.
	signal.signal(signal.SIGUSR2, signal.SIG_IGN)
	if sys.stderr is not None:
		faulthandler.register(signal.SIGUSR2, file=sys.stderr, all_threads=True)

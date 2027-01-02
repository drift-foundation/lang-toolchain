# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
# author: Sławomir Liszniański; created: 2025-12-09
"""
CLI entrypoint for `python -m lang.driftc`.
"""

if __name__ == "__main__":
	from . import stack_dump
	stack_dump.install()
	import sys
	from .driftc import main
	sys.exit(main())

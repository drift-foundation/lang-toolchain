# vim: set noexpandtab: -*- indent-tabs-mode: t -*-
"""Repro (finding research, not a suite test): a reopened FIFO keeps a stale
reactor HUP, so a reactor-class read spins on its carrier.

Run from the checkout root with the drift venv Python:
	PYTHONPATH=. python3 work/finding-std-io-reactor-file-timeout-kinds/repro_fifo_sticky_hup.py <timeout_ms>

Program (single carrier): open the FIFO read end; read "one" from writer 1;
read EOF after writer 1 leaves; nap 1 s (the harness opens writer 2, which
stays silent); then read once more with `<timeout_ms>`.  Writer 1's departure
latched `pending_hup` on the reactor watch (sticky until the fd is closed), so
every wait returns at once, the read gets EAGAIN again and the loop never
parks: the compute VT cannot run (`carrier-blocked`).
Build artifacts go under $TMPDIR.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from lang.tests.driver import test_std_io_reactor_file_kinds as t

WORK = """
fn _work(ready: &core.Arc<sync.AtomicInt>) nothrow -> String {
\tmatch io.file_builder("__FIFO__").timeout(_ms(__TIMEOUT__)).build() {
\t\tOk(f) => {
\t\t\tvar out = _read_once(f);
\t\t\tout = out + "|" + _read_once(f);
\t\t\t_nap(1000);
\t\t\tready.get().store(1, _so());
\t\t\tout = out + "|" + _read_once(f);
\t\t\tval _c = f.close();
\t\t\treturn out;
\t\t},
\t\tErr(e) => { ready.get().store(1, _so()); return "OPENERR:" + _err(e); }
\t}
}
"""


def main() -> None:
	timeout_ms = int(sys.argv[1])
	tmp = Path(tempfile.mkdtemp(prefix="sticky_hup_"))  # drift-tmp-root-audit: allow standalone repro, not run by tests
	fifo = tmp / "h.fifo"
	os.mkfifo(fifo)
	binary = t._compile(tmp, t._source(WORK, t._MAIN_JOIN, timeout_ms, fifo=fifo))
	proc = subprocess.Popen([str(binary)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	w = t._open_writer(fifo, time.monotonic() + 10)
	os.write(w, b"one")
	os.close(w)
	time.sleep(0.3)
	w2 = t._open_writer(fifo, time.monotonic() + 10)
	try:
		out, _err = proc.communicate(timeout=8)
		print(out.decode(), "rc", proc.returncode)
	except subprocess.TimeoutExpired:
		proc.kill()
		out, _err = proc.communicate()
		print("HUNG (killed after 8 s); partial stdout:", out.decode())
	os.close(w2)


if __name__ == "__main__":
	main()

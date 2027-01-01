"""run_probes.py TREE OUT [PREFIX..]: check all probes, drop the rejected ones, build and run the rest (plain and under valgrind).

TREE is a source tree with `just runtime-libs` done.  Keep TREE and OUT outside the checkout."""
import json, os, subprocess, sys
from pathlib import Path
from probes import P, source
tree, out = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(exist_ok=True, parents=True)
env = {**os.environ, 'PYTHONPATH': str(tree)}
def drift(src, *a):
	return subprocess.run([sys.executable, '-m', 'lang.driftc.driftc', '--stdlib-root', str(tree/'stdlib'), str(src), *a], cwd=tree, env=env, capture_output=True, text=True)
names = list(P); res = {n: {} for n in P}
only = sys.argv[3:] ; names = [n for n in names if not only or any(n.startswith(o) for o in only)]
while True:
	text = source(names); src = out/'probe.drift'; src.write_text(text)
	r = drift(src, '--json', '-o', str(out/'bin'))
	try: diags = [d for d in json.loads(r.stdout)['diagnostics'] if d['severity'] == 'error']
	except Exception: diags = []; print('NOJSON', r.returncode, r.stdout[-800:], r.stderr[-1500:])
	if not diags: break
	(out/f"diag{len(names)}.json").write_text(r.stdout)
	lines = text.split('\n'); bad = {}
	for d in diags:
		if (d.get('line') or 1) > len(lines) or 'probe' not in (d.get('file') or 'probe'): print('STDLIB', d.get('file'), d.get('line'), d['message']); continue
		ln = lines[(d.get('line') or 1) - 1]
		n = ln[3:].split('(')[0] if ln.startswith('fn ') else None
		if n in names: bad.setdefault(n, f"{d['phase']}: {d['message']}")
		else: print('PRELUDE', d.get('line'), d.get('phase'), d['message'], ln[:150])
	if not bad: print('not built: the errors left are not in a probe'); names = []; break
	for n, m in bad.items(): res[n]['rejected'] = m; names.remove(n)
	print('dropped', len(bad), flush=True)
for i, n in enumerate(names):
	a = ['x'] * i
	def go(cmd):
		try: return subprocess.run(cmd, capture_output=True, text=True, timeout=120)
		except subprocess.TimeoutExpired: return None
	r = go([str(out/'bin'), *a]); res[n]['exit'] = r.returncode if r else 'timeout'
	v = go(['valgrind', '-q', str(out/'bin'), *a]); res[n]['invalid_reads'] = v.stderr.count('Invalid read') if v else 'timeout'
(out/'res.json').write_text(json.dumps(res, indent=1))
for n, d in res.items():
	if d: print(f"{n:28} {d.get('rejected') or 'ACCEPTED exit=%s invalid_read=%s' % (d['exit'], d['invalid_reads'])}")

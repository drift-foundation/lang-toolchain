"""corpus.py TREE OUT [BATCH]: borrow-check every single-file e2e case that must compile, many cases per compile, each a module of its own.
OUT/found.json gets the borrow conflicts and the cases left out.  Keep TREE and OUT outside the checkout."""
import json, os, re, subprocess, sys
from pathlib import Path
tree, out = Path(sys.argv[1]), Path(sys.argv[2]); batch = int(sys.argv[3]) if len(sys.argv) > 3 else 60
out.mkdir(parents=True, exist_ok=True)
root = Path(__file__).resolve().parents[3]/'lang/tests/codegen/e2e'
cases = []; multi = 0; neg = 0
for d in sorted(p for p in root.iterdir() if p.is_dir() and (p/'expected.json').exists()):
	exp = json.loads((d/'expected.json').read_text())
	if exp.get('phase') or exp.get('diagnostics') or exp.get('mode') == 'compile': neg += 1; continue
	files = list(d.rglob('*.drift'))
	if len(files) != 1: multi += 1; continue
	cases.append((d.name, files[0]))
print(len(cases), 'cases;', neg, 'expect an error;', multi, 'of several files', flush=True)
env = {**os.environ, 'PYTHONPATH': str(tree)}
def check(group, tag):
	w = out/tag; w.mkdir(exist_ok=True); 
	for f in w.glob('**/*.drift'): f.unlink()
	srcs = []
	for i, (name, f) in enumerate(group):
		text = f.read_text(); m = re.search(r'^\s*module\s+([\w.]+)\s*;?', text, re.M)
		text = (text[:m.start(1)] + 'c_' + name + text[m.end(1):]) if m else f'module c_{name};' + text
		if m: text = re.sub(r'(?<![\w.])' + re.escape(m.group(1)) + r'(?=:\w)', 'c_' + name, text)
		p = w/f'c_{name}.drift'; p.write_text(text); srcs.append(str(p))
	e = w/'entry.drift'; e.write_text('module main;\npub fn main() nothrow -> Int { return 0; }\n'); srcs.append(str(e))
	r = subprocess.run([sys.executable, '-m', 'lang.driftc.driftc', '--stdlib-root', str(tree/'stdlib'), *srcs, '--allow-unsafe', '--test-build-only', '--json'], cwd=tree, env=env, capture_output=True, text=True)
	try: return [d for d in json.loads(r.stdout)['diagnostics'] if d['severity'] == 'error'], r
	except Exception: return None, r
found, skipped, checked = [], [], 0
def solve(group, tag):
	global checked
	while group:
		diags, r = check(group, tag)
		if diags is None:
			if len(group) == 1: skipped.append((group[0][0], 'crash ' + (r.stderr.strip().splitlines() or ['?'])[-1][:150])); return
			h = len(group)//2; solve(group[:h], tag); solve(group[h:], tag); return
		other = [d for d in diags if d['phase'] != 'borrowcheck']
		if not other:
			checked += len(group)
			for d in diags: found.append((Path(d.get('file') or '?').name, d.get('line'), d.get('column'), d['message'], [n if isinstance(n, str) else n.get('message') for n in d.get('notes') or []]))
			return
		bad = {Path(d.get('file') or '').stem[2:] for d in other} & {n for n, _ in group}
		if not bad:
			if len(group) == 1: skipped.append((group[0][0], other[0]['phase'] + ': ' + other[0]['message'][:150])); return
			h = len(group)//2; solve(group[:h], tag); solve(group[h:], tag); return
		for n in sorted(bad): skipped.append((n, next(d['phase'] + ': ' + d['message'][:150] for d in other if Path(d.get('file') or '').stem[2:] == n)))
		group = [c for c in group if c[0] not in bad]
only = os.environ.get('CASES')
if only: cases = [c for c in cases if c[0] in only.split(',')]
from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(2) as ex: list(ex.map(lambda i: solve(cases[i:i+batch], f'b{i}'), range(0, len(cases), batch)))
(out/'found.json').write_text(json.dumps({'checked': checked, 'found': found, 'skipped': skipped}, indent=1))
print('checked', checked, 'skipped', len(skipped), 'conflicts', len(found))

"""Probe programs for the finding. Each probe is a function; main runs the one selected by the number of arguments."""
PRE = '''module main;
import std.core as core;
import std.containers as ct;
import std.iter as iter;
import std.runtime as rt;
import std.concurrent as conc;
import std.json as json;
use trait iter.SinglePassIterator;
use trait iter.Iterable;
use trait iter.RandomAccessReadable;

struct View { r: &Int }
struct Str2 { a: Array<Int>, n: Int }
implement Str2 {
	pub fn first(self: &Str2) nothrow -> &Int { return &self.a[0]; }
	pub fn opt(self: &Str2) nothrow -> Optional<&Int> { return Optional::Some(&self.a[0]); }
	pub fn view(self: &Str2) nothrow -> View { return View(r = &self.a[0]); }
	pub fn first_mut(self: &mut Str2) nothrow -> &mut Int { return &mut self.a[0]; }
	pub fn pick(self: &Str2, key: &Int) nothrow -> &Int { return &self.a[*key]; }
}
fn same(p: &Int) nothrow -> &Int { return p; }
fn same_opt(p: &Int) nothrow -> Optional<&Int> { return Optional::Some(p); }
fn second(a: &Int, b: &Int) nothrow -> &Int { return b; }
fn either(a: &Int, b: &Int, c: Bool) nothrow -> Optional<&Int> { if c { return Optional::Some(a); } return Optional::Some(b); }
fn size_ref(xs: &Array<Int>, out: &Int) nothrow -> &Int { return out; }
fn grow(xs: &mut Array<Int>) nothrow -> Int { var i = 0; while i < 50 { xs.push(7); i = i + 1; } return 0; }
fn eat(xs: Array<Int>) nothrow -> Int { return xs.len; }
fn eats(s: Str2) nothrow -> Int { return s.n; }
fn mks() nothrow -> Str2 { return Str2(a = [42, 2, 3], n = 0); }
fn reads(s: &mut Str2) nothrow -> Int { s.a = [1]; return 0; }
fn opt(o: Optional<&Int>) nothrow -> Int { return match o { Some(p) => { *p }, None => { 99 } }; }
fn mkd() nothrow -> ct.Deque<Int> { var d = ct.deque<type Int>(); d.push_back(42); return move d; }
fn growd(d: &mut ct.Deque<Int>) nothrow -> Int { var i = 0; while i < 50 { d.push_back(7); i = i + 1; } return 0; }
fn mkm() nothrow -> ct.HashMap<Int, Int> { var m = ct.hash_map<type Int, Int>(); val _ = m.insert(1, 42); return move m; }
fn growm(m: &mut ct.HashMap<Int, Int>) nothrow -> Int { var i = 2; while i < 90 { val _ = m.insert(i, 7); i = i + 1; } return 0; }
fn mkt() -> ct.TreeMap<Int, Int> { var m = ct.tree_map<type Int, Int>(); val _ = m.insert(1, 42); return move m; }
fn growt(m: &mut ct.TreeMap<Int, Int>) -> Int { var i = 2; while i < 90 { val _ = m.insert(i, 7); i = i + 1; } return 0; }
'''
P = {}
X = 'var xs: Array<Int> = [42, 2, 3];'
XM = {'assign': 'xs = [1];', 'builtin': 'xs.reserve(500);', 'byref': 'val z = grow(xs);', 'move': 'val n = eat(move xs);'}
def trio(name, hold, read, pre=X, muts=XM, throws=False):
	for k, m in muts.items():
		P[f'{name}_{k}'] = (f'{pre} {hold} {m} {read}', throws)
trio('ctl_borrow', 'val r = &xs[0];', 'return *r;')
trio('ctl_get', 'val r = xs.get(0);', 'return opt(r);')
trio('fn_ref', 'val r = same(xs[0]);', 'return *r;')
trio('fn_optref', 'val r = same_opt(xs[0]);', 'return opt(r);')
trio('struct_ref', 'val v = View(r = &xs[0]);', 'return *v.r;')
trio('some_ref', 'val v = Optional::Some(&xs[0]);', 'return opt(v);')
trio('list_get', 'val v = [xs.get(0)];', 'return opt(v[0]);')
trio('list_ref', 'val v = [&xs[0]];', 'return *v[0];')
trio('callback', 'val r = &xs[0]; val cb = core.callback0(| | captures(copy r) nothrow => *r);', 'return cb.call();')
trio('callback_struct', 'val w = View(r = &xs[0]); val cb = core.callback0(| | captures(move w) nothrow => *w.r);', 'return cb.call();')
trio('range', 'val v = xs.range();', 'return v.len();', throws=True)
trio('next_by_hand', 'val p = &xs; var it = p.iter(); val o = it.next();', 'return opt(o);')
D = 'var d = mkd();'
DM = {'assign': 'd = mkd();', 'builtin': 'val z = d.pop_front(); d.push_back(5);', 'byref': 'val z = growd(d);', 'move': 'val e = move d; val z = growd2(move e);'}
trio('deque_at', 'val r = d.at(0);', 'return *r;', D, DM, True)
trio('deque_get', 'val r = d.get(0);', 'return opt(r);', D, DM)
M = 'var m = mkm(); val k = 1;'
MM = {'assign': 'm = mkm();', 'builtin': 'val z = m.remove(k);', 'byref': 'val z = growm(m);', 'move': 'val z = eatm(move m);'}
trio('hashmap_get', 'val r = m.get(k);', 'return opt(r);', M, MM)
T = 'var m = mkt(); val k = 1;'
TM = {'assign': 'm = mkt();', 'builtin': 'val z = m.remove(k);', 'byref': 'val z = growt(m);', 'move': 'val z = eatt(move m);'}
trio('treemap_get', 'val r = m.get(k);', 'return opt(r);', T, TM, True)
trio('mapiter_next', 'var it = m.iter(); val o = it.next();', 'return item(move o);', 'var m = mkm(); val k = 1;', MM)
J = 'var n = node("{\\"a\\": 42}"); var s = 0;'
P['for_entries_assign'] = (J + ' for e in n.entries() { n = node("[1]"); s = s + num(e.value); return s; } return s;', False)
P['for_entries_call'] = (J + ' for e in n.entries() { val z = renode(n); s = s + num(e.value); return s; } return s;', False)
# The shape of Job 095: a method result that borrows its receiver.
S = 'var s = mks();'
SM = {'assign': 's = mks();', 'byref': 'val z = reads(s);', 'move': 'val n = eats(move s);'}
trio('m_ref', 'val r = s.first();', 'return *r;', S, SM)
trio('m_opt', 'val r = s.opt();', 'return opt(r);', S, SM)
trio('m_view', 'val v = s.view();', 'return *v.r;', S, SM)
trio('m_refmut', 'val r = s.first_mut();', 'return *r;', S, SM)
trio('box_get', 'val r = b.get();', 'return *r;', 'var b = core.box(42);', {'assign': 'b = core.box(1);', 'move': 'val z = eatb(move b);'})
trio('arc_get', 'val r = b.get();', 'return *r;', 'var b = conc.arc(42);', {'assign': 'b = conc.arc(1);', 'move': 'val z = eata(move b);'})
P['guard_move_stack'] = ('var st = rt.scoped_stack<type Int>(); val g = st.push(42); val z = eatst(move st); return g.depth() + 42;', False)
P['guard_peek_after_pop'] = ('var st = rt.scoped_stack<type Array<Int>>(); var r: Optional<&Array<Int>> = Optional::None(); if true { val g = st.push([42, 2]); r = st.peek(); } return match r { Some(a) => { a[0] }, None => { 98 } };', False)
# Which argument: the change is to an argument the result does not borrow (valid), and to the one it does.
P['two_args_change_other'] = ('var a: Array<Int> = [1]; var b: Array<Int> = [42, 2, 3]; val r = second(a[0], b[0]); a = [5]; return *r;', False)
P['two_args_change_source'] = ('var a: Array<Int> = [1]; var b: Array<Int> = [42, 2, 3]; val r = second(a[0], b[0]); b = [5]; return *r;', False)
P['recv_change_key'] = ('val s = mks(); var k = 0; val r = s.pick(k); k = 7; return *r;', False)
P['map_change_key'] = ('val m = mkm(); var k = 1; val r = m.get(k); k = 7; return opt(r);', False)
P['either_change_second'] = ('var a: Array<Int> = [1]; var b: Array<Int> = [42, 2, 3]; val r = either(a[0], b[0], false); b = [5]; return opt(r);', False)
P['x_reborrow_through_mut'] = (X + ' var w = MutWrap(m = &mut xs); val r = w.cur(); val z = w.reset(); return *r;', False)
P['x_guard_peek_after_pop'] = ('var st = rt.scoped_stack<type Array<Int>>(); var r: Optional<&Array<Int>> = Optional::None(); if true { val g = st.push([42, 2]); r = g.peek(); } return match r { Some(a) => { a[0] }, None => { 98 } };', False)
P['x_mutex_ref_after_unlock'] = ('val mx = conc.mutex(42); var g = mx.lock(); val r = g.get_mut(); val z = eatg(move g); *r = 41; return *r + 1;', False)
P['x_downcast_box_dropped'] = ('var b = rt.type_box([42, 2]); val r = rt.downcast<type Array<Int> >(b); b = rt.type_box(1); return match r { Some(a) => { a[0] }, None => { 98 } };', False)
P['x_registry_ref_after_set'] = ('val _a = rt.thread_registry().set<type Reg>(Reg(a = [42, 2])); val r = rt.get<type Reg>(rt.thread_registry()); val _b = rt.thread_registry().set<type Reg>(Reg(a = [1])); return match r { Some(q) => { q.a[0] }, None => { 98 } };', False)
P['x_two_mut_items'] = (X + ' var p = &mut xs; var it = p.iter(); val a = it.next(); val b = it.next(); return match a { Some(q) => { *q }, None => { 99 } };', False)
P['x_guard_destructor_order'] = ('var st = rt.scoped_stack<type Int>(); val g = st.push(1); val k = g.depth(); val g2 = st.push(2); return k + g2.depth() + 39;', False)
P['x_condvar_idiom'] = ('val mx = conc.mutex(42); val cv = conc.condvar(); var g = mx.lock(); val v = g.get_mut(); val z = cv.wait_timeout(g, conc.Duration(millis = 1)); return *v;', False)
P['x_destructor_reads_freed'] = ('var out = 0; if true { var xs: Array<Int> = [42, 2, 3]; val d = Reader(r = &xs[0], out = &mut out); val k = *d.r; xs = [1]; } return out;', False)
P['callback_of_call_result'] = (X + ' val r = same(xs[0]); val cb = core.callback0(| | captures(copy r) nothrow => *r); xs = [1]; return cb.call();', False)
# Valid: the last use is before the change.
P['ok_condvar_reborrowed'] = ('val mx = conc.mutex(false); val cv = conc.condvar(); var g = mx.lock(); var n = 0; while not *g.get_mut() { val z = cv.wait_timeout(g, conc.Duration(millis = 1)); n = n + 1; if n == 2 { val w = g.get_mut(); *w = true; } } return n + 40;', False)
P['ok_ended_fn'] = (X + ' val r = same(xs[0]); val k = *r; xs = [1]; return k;', False)
P['ok_ended_view'] = (X + ' val v = View(r = &xs[0]); val k = *v.r; xs = [1]; return k;', False)
P['ok_ended_map'] = ('var m = mkm(); val k = opt(m.get(1)); m.clear(); return k;', False)
P['ok_copied_out'] = ('var m = mkm(); val k = match m.get(1) { Some(p) => { *p }, None => { 0 } }; val z = growm(m); return k;', False)
EXTRA = '''struct MutWrap { m: &mut Array<Int> }
struct Reader { r: &Int, out: &mut Int }
implement core.Destructible for Reader { pub fn destroy(self: Reader) nothrow -> Void { *self.out = *self.r; } }
struct Reg { a: Array<Int> }
implement MutWrap {
	pub fn cur(self: &MutWrap) nothrow -> &Int { return &self.m[0]; }
	pub fn reset(self: &mut MutWrap) nothrow -> Int { *self.m = [1]; return 0; }
}
fn eatg(g: conc.MutexGuard<Int>) nothrow -> Int { return 0; }
fn item(o: Optional<ct.HashMapItemRef<Int, Int>>) nothrow -> Int { return match o { Some(p) => { *p.value }, None => { 99 } }; }
fn node(s: String) nothrow -> json.JsonNode { return match json.parse(s) { Ok(n) => { move n }, Err(e) => { json.JsonNode::Null() } }; }
fn renode(n: &mut json.JsonNode) nothrow -> Int { *n = node("[1]"); return 0; }
fn num(n: &json.JsonNode) nothrow -> Int { return match n.as_int() { Some(v) => { v }, None => { 97 } }; }
fn growd2(d: ct.Deque<Int>) nothrow -> Int { return 0; }
fn eatm(m: ct.HashMap<Int, Int>) nothrow -> Int { return 0; }
fn eatt(m: ct.TreeMap<Int, Int>) nothrow -> Int { return 0; }
fn eatb(b: core.Box<Int>) nothrow -> Int { return 0; }
fn eata(b: conc.Arc<Int>) nothrow -> Int { return 0; }
fn eatst(b: rt.ScopedStack<Int>) nothrow -> Int { return 0; }
'''
def source(names):
	out = [PRE + EXTRA]
	for n in names:
		b, t = P[n]
		out.append(f"fn {n}() {'' if t else 'nothrow '}-> Int {{ {b} }}\n")
	out.append('pub fn main(argv: Array<String>) nothrow -> Int {\n\tval c = argv.len - 1;\n')
	for i, n in enumerate(names):
		call = f'try {n}() catch {{ 77 }}' if P[n][1] else f'{n}()'
		out.append(f'\tif c == {i} {{ return {call}; }}\n')
	out.append('\treturn 100;\n}\n')
	return ''.join(out)

"""Probe programs of DESIGN.md section 3.

The directory given must be a built export of the tree (`just runtime-libs`) at $TMPDIR/<dir>; output goes to $TMPDIR/r.
Usage: TMPDIR=... python3 probes.py <dir> [PROBE...]
"""
import subprocess,sys,json,os
from concurrent.futures import ThreadPoolExecutor
T=os.environ['TMPDIR']
P='module main;\nimport std.core as core;\nimport std.mem as mem;\nimport std.concurrent as conc;\nimport std.runtime as rt;\nimport std.ffi as ffi;\n'
C={
'u_local': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\nfn mk() nothrow -> Peek { val o = Owner(n = 1); return peek(o); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }",
'u_assign': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\nfn mk(a: &Owner) nothrow -> Peek { var g = peek(a); val o = Owner(n = 1); unsafe { g.p = mem.ptr_from_ref<type Owner>(o); } return move g; }\npub fn main() nothrow -> Int { val a = Owner(n = 1); val g = mk(a); return 0; }",
'u_assign_callee': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\nfn set(g: &mut Peek, o: &Owner) nothrow -> Void { unsafe { g.p = mem.ptr_from_ref<type Owner>(o); } }\nfn mk(a: &Owner) nothrow -> Peek { var g = peek(a); val o = Owner(n = 1); set(g, o); return move g; }\npub fn main() nothrow -> Int { val a = Owner(n = 1); val g = mk(a); return 0; }",
'u_replace': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\nfn mk(a: &Owner) nothrow -> Peek { var g = peek(a); val o = Owner(n = 1); unsafe { val _ = mem.replace<type mem.Ptr<Owner> >(g.p, mem.ptr_from_ref<type Owner>(o)); } return move g; }\npub fn main() nothrow -> Int { val a = Owner(n = 1); val g = mk(a); return 0; }",
'u_ptr_local': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\nfn mk() nothrow -> Peek { val o = Owner(n = 1); unsafe { val p = mem.ptr_from_ref<type Owner>(o); val q = p; return Peek(p = q); } }\npub fn main() nothrow -> Int { val g = mk(); return 0; }",
'u_ptr_helper': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\nfn raw(o: &Owner) nothrow -> mem.Ptr<Owner> { unsafe { return mem.ptr_from_ref<type Owner>(o); } }\nfn mk() nothrow -> Peek { val o = Owner(n = 1); return Peek(p = raw(o)); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }",
'u_on_int': "struct Bad { @borrowed n: Int }\npub fn main() nothrow -> Int { val g = Bad(n = 1); return g.n - 1; }",
'u_ok': "struct Owner { n: Int }\nstruct Peek { @borrowed p: mem.Ptr<Owner> }\nfn peek(o: &Owner) nothrow -> Peek { unsafe { return Peek(p = mem.ptr_from_ref<type Owner>(o)); } }\npub fn main() nothrow -> Int { val o = Owner(n = 1); val g = peek(o); return 0; }",
'u_heap': "struct Own { b: mem.RawBuffer<Int> }\nstruct View { @borrowed p: mem.Ptr<Int> }\nfn view(s: &mut Own) nothrow -> View { unsafe { var b = mem.alloc_uninit<type Int>(1); mem.write<type Int>(b, 0, 7); val v = View(p = mem.ptr_from_ref<type Int>(mem.ptr_at_ref<type Int>(b, 0))); val old = mem.replace<type mem.RawBuffer<Int> >(s.b, move b); mem.dealloc<type Int>(move old); return v; } }\npub fn main() nothrow -> Int { unsafe { var s = Own(b = mem.alloc_uninit<type Int>(1)); val v = view(s); return 0; } }",
# rejected wanted
'return': 'fn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); return st.push(1); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }',
'return_local': 'fn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); val g = st.push(1); return move g; }\npub fn main() nothrow -> Int { val g = mk(); return 0; }',
'return_optional': 'fn mk() nothrow -> Optional<rt.ScopeGuard<Int>> { var st = rt.scoped_stack<type Int>(); return Optional::Some(st.push(1)); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }',
'return_struct': 'struct H { g: rt.ScopeGuard<Int> }\nfn mk() nothrow -> H { var st = rt.scoped_stack<type Int>(); return H(g = st.push(1)); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }',
'return_box': 'fn mk() nothrow -> core.Box<rt.ScopeGuard<Int>> { var st = rt.scoped_stack<type Int>(); return core.box(st.push(1)); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }',
'store_outer': 'pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Int>> = Optional::None(); if true { var st = rt.scoped_stack<type Int>(); o = Optional::Some(st.push(1)); } return 0; }',
'store_array': 'pub fn main() nothrow -> Int { var o: Array<rt.ScopeGuard<Int>> = []; if true { var st = rt.scoped_stack<type Int>(); o.push(st.push(1)); } return 0; }',
'store_param': 'fn f(o: &mut Array<rt.ScopeGuard<Int>>) nothrow -> Void { var st = rt.scoped_stack<type Int>(); o.push(st.push(1)); }\npub fn main() nothrow -> Int { var o: Array<rt.ScopeGuard<Int>> = []; f(o); return 0; }',
'store_registry': 'fn f() nothrow -> Void { var st = rt.scoped_stack<type Int>(); val r = rt.thread_registry(); val _ = r.set<type rt.ScopeGuard<Int> >(st.push(1)); }\npub fn main() nothrow -> Int { f(); return 0; }',
'helper': 'fn h(st: &mut rt.ScopedStack<Int>) nothrow -> rt.ScopeGuard<Int> { return st.push(1); }\nfn mk() nothrow -> rt.ScopeGuard<Int> { var st = rt.scoped_stack<type Int>(); return h(st); }\npub fn main() nothrow -> Int { val g = mk(); return 0; }',
'temporary': 'pub fn main() nothrow -> Int { val g = rt.scoped_stack<type Int>().push(1); return 0; }',
'block_value': 'pub fn main() nothrow -> Int { val g = match 1 { default => { var st = rt.scoped_stack<type Int>(); st.push(1) } }; return 0; }',
'capture': 'fn mk() nothrow -> core.Callback0<Int> { var st = rt.scoped_stack<type Int>(); val g = st.push(1); return core.callback0(| | captures(move g) => { return 1; }); }\npub fn main() nothrow -> Int { var c = mk(); return c.call(); }',
# limits
'same_scope_order': 'pub fn main() nothrow -> Int { var o: Optional<rt.ScopeGuard<Int>> = Optional::None(); var st = rt.scoped_stack<type Int>(); o = Optional::Some(st.push(1)); return 0; }',
'moved_stack': 'fn eat(st: rt.ScopedStack<Int>) nothrow -> Void { }\npub fn main() nothrow -> Int { var st = rt.scoped_stack<type Int>(); val g = st.push(1); eat(move st); return 0; }',
'ref_moved_owner': 'struct S { a: Array<Int> }\nstruct R { r: &S }\nfn eat(st: S) nothrow -> Void { }\npub fn main() nothrow -> Int { var st = S(a = [1]); val g = R(r = &st); eat(move st); return g.r.a[0]; }',
# valid
'ok_scoped': 'pub fn main() nothrow -> Int { var st = rt.scoped_stack<type Int>(); if true { val g = st.push(1); if st.depth() != 1 { return 1; } val g2 = st.push(2); if st.depth() != 2 { return 2; } } if st.depth() != 0 { return 3; } return 0; }',
'ok_param': 'fn h(st: &mut rt.ScopedStack<Int>) nothrow -> Optional<rt.ScopeGuard<Int>> { val g = st.push(1); return Optional::Some(move g); }\npub fn main() nothrow -> Int { var st = rt.scoped_stack<type Int>(); if true { val g = h(st); if st.depth() != 1 { return 1; } } return st.depth(); }',
'ok_ret_registry': 'struct S { s: rt.ScopedStack<Int> }\nfn h() nothrow -> Optional<rt.ScopeGuard<Int>> { match rt.get_mut<type S>(rt.thread_registry()) { Some(s) => { return Optional::Some(s.s.push(1)); }, None => { return Optional::None(); } } }\npub fn main() nothrow -> Int { val _ = rt.thread_registry().set<type S>(S(s = rt.scoped_stack<type Int>())); val g = h(); match rt.get<type S>(rt.thread_registry()) { Some(s) => { return s.s.depth() - 1; }, None => { return 9; } } }',
}
def run(k,d,tag):
    dd=f'{T}/r/{tag}_{k}'; os.makedirs(dd,exist_ok=True); f=dd+'/main.drift'; open(f,'w').write(P+C[k]+'\n')
    cwd=f'{T}/{d}'; b=dd+'/bin'
    if os.path.exists(b): os.remove(b)
    e=dict(os.environ,PYTHONPATH='.')
    py='/opt/drift-venv/bin/python3'
    c=subprocess.run([py,'-m','lang.driftc.driftc','--test-build-only','--allow-unsafe','--stdlib-root',cwd+'/stdlib',f,'--json'],cwd=cwd,capture_output=True,text=True,env=e)
    try: m=[x['message'][:170] for x in json.loads(c.stdout)['diagnostics'] if x['severity']=='error']
    except Exception: m=['?? '+c.stderr[-300:]]
    if m: return f'{k:18} REJECT {m}'
    c=subprocess.run([py,'-m','lang.driftc.driftc','--dev','--allow-unsafe','--stdlib-root',cwd+'/stdlib',f,'--entry','main::main','-o',b],cwd=cwd,capture_output=True,text=True,env=e)
    if c.returncode: return f'{k:18} CHECK-OK COMPILE-FAIL {(c.stdout+c.stderr)[-1500:]}'
    return f'{k:18} ACCEPT run rc={subprocess.run([b],capture_output=True).returncode}'
if __name__=='__main__':
    d=sys.argv[1]; ks=sys.argv[2:] or list(C)
    with ThreadPoolExecutor(3) as p:
        for l in p.map(lambda k:run(k,d,d),ks): print(l,flush=True)
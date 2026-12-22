import os, select, errno, tempfile, time
EV = {select.POLLIN:'IN', select.POLLHUP:'HUP', select.POLLERR:'ERR', select.POLLOUT:'OUT'}
def evs(m): return '|'.join(n for b,n in EV.items() if m & b) or 'none'
def pollfd(fd, ms=200):
    p = select.poll(); p.register(fd, select.POLLIN)
    r = p.poll(ms); return evs(r[0][1]) if r else 'none'
def epollfd(fd, ms=0.2):
    e = select.epoll(); e.register(fd, select.EPOLLIN | select.EPOLLRDHUP)
    r = e.poll(ms); e.close()
    return evs(r[0][1]) if r else 'none'
def rd(fd):
    try: return repr(os.read(fd, 16))
    except BlockingIOError: return 'EAGAIN'
def check(name, got, want):
    print(f"{'OK  ' if got == want else 'FAIL'} {name}: got {got}, want {want}")
    return got == want
ok = True
d = tempfile.mkdtemp(); p = os.path.join(d, 'f'); os.mkfifo(p)  # drift-tmp-root-audit: allow standalone FIFO probe, not run by tests

# A. read side, no writer ever
r = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
ok &= check('A1 poll, no writer yet', pollfd(r), 'none')
ok &= check('A2 epoll, no writer yet', epollfd(r), 'none')
ok &= check('A3 read, no writer yet (the fake EOF)', rd(r), "b''")
# B. writer connects, writes nothing
w = os.open(p, os.O_WRONLY | os.O_NONBLOCK)
ok &= check('B1 poll, writer open, no data', pollfd(r), 'none')
ok &= check('B2 read, writer open, no data', rd(r), 'EAGAIN')
# C. data
os.write(w, b'x')
ok &= check('C1 poll, data', pollfd(r), 'IN')
ok &= check('C2 epoll, data', epollfd(r), 'IN')
ok &= check('C3 read data', rd(r), "b'x'")
# D. writer closes -> real EOF
os.close(w)
ok &= check('D1 poll after writer closed', pollfd(r), 'HUP')
ok &= check('D2 epoll after writer closed', epollfd(r), 'HUP')
ok &= check('D3 read after writer closed', rd(r), "b''")
os.close(r)

# E. writer comes and goes before the reader ever polls (open, write, close, then reader opens? no: reader first)
r = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
w = os.open(p, os.O_WRONLY | os.O_NONBLOCK); os.write(w, b'yz'); os.close(w)
ok &= check('E1 poll, writer wrote+closed', pollfd(r), 'IN|HUP')
ok &= check('E2 read data', rd(r), "b'yz'")
ok &= check('E3 poll after drain', pollfd(r), 'HUP')
os.close(r)

# F. writer opened and closed without data, reader opened before
r = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
w = os.open(p, os.O_WRONLY | os.O_NONBLOCK); os.close(w)
ok &= check('F1 poll, writer came and left, no data', pollfd(r), 'HUP')
# G. second writer after HUP: does HUP clear?
w = os.open(p, os.O_WRONLY | os.O_NONBLOCK)
ok &= check('G1 poll, new writer open', pollfd(r), 'none')
os.close(w); os.close(r)

# H. epoll wake-up when a writer first appears and writes (park-then-wake path)
r = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
e = select.epoll(); e.register(r, select.EPOLLIN | select.EPOLLRDHUP)
pid = os.fork()
if pid == 0:
    time.sleep(0.3); w = os.open(p, os.O_WRONLY); os.write(w, b'late'); os.close(w); os._exit(0)
t0 = time.monotonic(); res = e.poll(5); dt = time.monotonic() - t0
os.waitpid(pid, 0)
ok &= check('H1 epoll wakes when a late writer writes', evs(res[0][1]) if res else 'none', 'IN|HUP' if res and res[0][1] & select.EPOLLHUP else 'IN')
print(f"     (woke after {dt:.2f}s)")
ok &= check('H2 read late data', rd(r), "b'late'")
e.close(); os.close(r)

# W. write side
try: os.open(p, os.O_WRONLY | os.O_NONBLOCK); got = 'opened'
except OSError as ex: got = errno.errorcode[ex.errno]
ok &= check('W1 write open, no reader', got, 'ENXIO')
r = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
w = os.open(p, os.O_WRONLY | os.O_NONBLOCK)
ok &= check('W2 write open after reader', 'opened', 'opened')
os.close(w); os.close(r)
os.unlink(p); os.rmdir(d)
print('ALL OK' if ok else 'SOME CHECKS FAILED'); print('kernel', os.uname().release)

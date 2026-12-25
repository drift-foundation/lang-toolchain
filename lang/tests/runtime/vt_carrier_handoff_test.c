/* Whitebox runtime unit test: who may resume a VT, and who may free its stack.
 *
 * This is a TEST-ONLY translation unit: it #includes the runtime source so it can
 * read the run queue and the VT record directly.  The runtime itself gets no hook
 * for it; the interleavings are forced from outside, by wrapping three libc calls
 * the runtime makes at the interesting points.
 *
 * Invariant 1 (one wake, one run-queue entry): while a VT is RUNNING, no run-queue
 *   entry for it may exist.  A park that takes the latched wake token must first
 *   take PARKED back from a concurrent resumer; if the resumer already claimed and
 *   enqueued the VT, the park has to suspend and be resumed through that entry.
 *   Otherwise the entry survives, the VT finishes, its carrier unmaps the stack and
 *   then switches onto it from the stale entry (SIGSEGV in drift_swapcontext).
 * Invariant 2 (one owner): a carrier that suspended a VT must not look at it again
 *   once it has cleared carrier_tid: another carrier may be running the VT, or may
 *   have finished it.  A stale look at vt->state makes it free a stack in use.
 *
 * Scenarios (argv[1]):
 *   park | park-until   scripted invariant 1, checked on the run queue
 *   root-exit           scripted invariant 1, then main returns (the reported crash)
 *   child-exit          scripted invariant 1, then a spawned child finishes, joined
 *   handoff | handoff-direct   scripted invariant 2, scheduler loop / poll loop
 *   stress N            unscripted: N jobs through the real blocking pool
 *   stress-children N   unscripted: N children, one job each, joined
 *   stress-wakers N     unscripted: N parks against two threads that keep waking
 *   stress-carriers N   unscripted: N yields on four carriers
 *
 * Built and run by lang/tests/driver/test_vt_carrier_handoff.py.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <pthread.h>
#include <time.h>

static int hook_clock_gettime(clockid_t clk, struct timespec *ts);
static int hook_setspecific(pthread_key_t key, const void *value);
static int hook_mutex_lock(pthread_mutex_t *mu);
#define clock_gettime hook_clock_gettime
#define pthread_setspecific hook_setspecific
#define pthread_mutex_lock hook_mutex_lock
#include "posix/thread_runtime.c"
#undef clock_gettime
#undef pthread_setspecific
#undef pthread_mutex_lock

/* Externs of sibling runtime TUs that these scenarios never reach. */
void drift_liveness_thread_start(void) {}
void drift_liveness_thread_shutdown(void) {}
char *drift_string_to_cstr(DriftString s) { (void)s; return 0; }
void drift_string_release(DriftString s) { (void)s; }
_Noreturn void drift_contract_fail(const char *what) { (void)what; abort(); }

static atomic_int failures = 0;
#define CHECK(cond, ...) do { \
	if (!(cond)) { \
		atomic_fetch_add(&failures, 1); \
		fprintf(stderr, "FAIL %s:%d: ", __func__, __LINE__); \
		fprintf(stderr, __VA_ARGS__); \
		fputc('\n', stderr); \
	} \
} while (0)

/* ---- scripted wakes (invariant 1) ----------------------------------------
 * The runtime reads the clock once between "no token latched" and "publish
 * PARKED", and again (DRIFT_TEST_PARK_PAUSE_US) between "publish PARKED" and the
 * token re-check.  Deliver one wake at each point.  drift_thread_unpark works on
 * the target's record only, so calling it on this thread is the same interleaving
 * as two resumers on other threads. */
static _Atomic(DriftVt *) wake_vt = NULL;
static atomic_int wake_step = 0;

static int hook_clock_gettime(clockid_t clk, struct timespec *ts) {
	DriftVt *vt = atomic_load(&wake_vt);
	if (vt && drift_vt_tls_get() == vt) {
		int step = atomic_load(&wake_step);
		int st = atomic_load(&vt->state);
		if (step == 0 && st == DRIFT_VT_RUNNING) {
			atomic_store(&wake_step, 1);
			drift_thread_unpark((uint64_t)vt);   /* latches the token */
		} else if (step == 1 && st == DRIFT_VT_PARKED) {
			atomic_store(&wake_step, 2);
			drift_thread_unpark((uint64_t)vt);   /* claims PARKED and enqueues */
		}
	}
	return clock_gettime(clk, ts);
}

/* Run-queue entries for `vt` on its executor. */
static int queued_entries(DriftVt *vt) {
	int n = 0;
	pthread_mutex_lock(&vt->exec->mu);
	for (ExecNode *e = vt->exec->head; e; e = e->next) n += e->vt == vt;
	pthread_mutex_unlock(&vt->exec->mu);
	return n;
}

/* One park of the calling VT with both scripted wakes. */
static void scripted_park(int until) {
	DriftVt *vt = drift_vt_tls_get();
	int64_t deadline_ms = drift_now_ms() + 60000;   /* read the clock before arming */
	atomic_store(&wake_step, 0);
	atomic_store(&wake_vt, vt);
	if (until) drift_thread_park_until(deadline_ms);
	else drift_thread_park(0);
	atomic_store(&wake_vt, NULL);
	CHECK(atomic_load(&wake_step) == 2, "scripted wakes not delivered (step %d)", atomic_load(&wake_step));
}

static int64_t park_common(int until) {
	DriftVt *vt = drift_vt_tls_get();
	scripted_park(until);
	int n = queued_entries(vt);
	CHECK(n == 0, "VT is running with %d run-queue entries left behind", n);
	CHECK(atomic_load(&vt->park_token) == 0, "wake token left behind");
	/* Do not resume a finished VT here: this scenario only reports. */
	pthread_mutex_lock(&vt->exec->mu);
	while (drift_exec_remove_vt_locked(vt->exec, vt)) {}
	pthread_mutex_unlock(&vt->exec->mu);
	return 0;
}
static int64_t main_park(void) { return park_common(0); }
static int64_t main_park_until(void) { return park_common(1); }

static int64_t main_root_exit(void) { scripted_park(0); return 0; }

/* ---- child VTs ------------------------------------------------------------ */
static uint64_t spawn_on(uint64_t exec, void (*fn)(void *), void *data) {
	/* One vtable per body, kept reachable for the whole run (only main spawns). */
	static struct SpawnVTable { DriftCallbackVTable vt; struct SpawnVTable *next; } *vtables = NULL;
	struct SpawnVTable *v = vtables;
	while (v && v->vt.call != (void *)fn) v = v->next;
	if (!v) {
		v = calloc(1, sizeof(*v));
		v->vt.call = (void *)fn;
		v->next = vtables;
		vtables = v;
	}
	DriftIface cb;
	memset(&cb, 0, sizeof(cb));
	cb.data = data;
	cb.vtable = &v->vt;
	uint64_t h = drift_thread_spawn(&cb, exec);
	CHECK(drift_exec_submit(exec, h) == 0, "submit refused");
	return h;
}

static void child_scripted(void *data) { (void)data; scripted_park(0); }

static int64_t main_child_exit(void) {
	drift_thread_join(spawn_on(drift_exec_default_get(), child_scripted, NULL));
	return 0;
}

/* ---- scripted carrier handoff (invariant 2) --------------------------------
 * X suspends on carrier C1.  C1 is held inside drift_vt_tls_set(NULL), i.e. right
 * after it gave up carrier_tid, until carrier C2 has run X to FINISHED.  C2 is held
 * on X's own stack until C1 has moved on (its next mutex lock comes after any stack
 * free it does).  A C1 that still acts on X unmaps the stack under C2. */
static _Atomic(DriftVt *) hand_vt = NULL;
static atomic_int hand_step = 0;    /* 1: C1 held, 2: X finished, 3: C1 moved on */
static __thread int hand_is_c1 = 0;

static int hook_setspecific(pthread_key_t key, const void *value) {
	DriftVt *vt = atomic_load(&hand_vt);
	if (vt && !value && key == drift_vt_tls_key && pthread_getspecific(key) == vt) {
		int expected = 0;
		if (atomic_compare_exchange_strong(&hand_step, &expected, 1)) {
			while (atomic_load(&hand_step) != 2) sched_yield();
			hand_is_c1 = 1;
		} else if (atomic_load(&vt->state) == DRIFT_VT_FINISHED) {
			atomic_store(&hand_vt, NULL);
			atomic_store(&hand_step, 2);
			while (atomic_load(&hand_step) != 3) sched_yield();
		}
	}
	return pthread_setspecific(key, value);
}

static int hook_mutex_lock(pthread_mutex_t *mu) {
	if (hand_is_c1) {
		hand_is_c1 = 0;
		atomic_store(&hand_step, 3);
	}
	return pthread_mutex_lock(mu);
}

static int hand_fd = -1;

static void child_handoff(void *data) {
	DriftVt *vt = drift_vt_tls_get();
	if (data) {
		/* Be resumed in place by the default executor's polling worker. */
		drift_reactor_register_io((uint64_t)hand_fd, EPOLLIN, (uint64_t)vt, 0);
		drift_thread_park(0);
	}
	atomic_store(&hand_vt, vt);
	drift_thread_yield();
	while (atomic_load(&hand_step) != 1) sched_yield();
}

static int64_t handoff_common(int direct) {
	uint64_t exec = drift_exec_create(2, 2, 0, 0, 1, 0);
	(void)drift_reactor_default_get();
	hand_fd = eventfd(0, EFD_NONBLOCK);
	uint64_t before = atomic_load(&drift_completed_counter);
	uint64_t h = spawn_on(exec, child_handoff, direct ? (void *)1 : NULL);
	if (direct) {
		while (atomic_load(&((DriftVt *)h)->state) != DRIFT_VT_PARKED) sched_yield();
		drift_test_eventfd_write((uint64_t)hand_fd, 1);
	}
	drift_thread_join(h);
	uint64_t done = atomic_load(&drift_completed_counter) - before;
	CHECK(done == 1, "child finished %llu times", (unsigned long long)done);
	CHECK(atomic_load(&hand_step) == 3, "handoff not exercised (step %d)", atomic_load(&hand_step));
	CHECK((atomic_load(&drift_test_direct_resume_claims) > 0) == (direct != 0), "wrong resume path");
	close(hand_fd);
	return 0;
}
static int64_t main_handoff(void) { return handoff_common(0); }
static int64_t main_handoff_direct(void) { return handoff_common(1); }

/* ---- unscripted stress ---------------------------------------------------- */
static long stress_n = 0;
static atomic_long stress_stale = 0;

static void noop_job(DriftBlockingJob *job) { (void)job; }
static void free_job(DriftBlockingJob *job) { free(job); }

/* Same protocol as the std.fs / std.io blocking-pool operations. */
static void one_blocking_job(void) {
	DriftVt *vt = drift_vt_tls_get();
	DriftBlockingJob *job = calloc(1, sizeof(*job));
	job->job_fn = noop_job;
	job->destroy_fn = free_job;
	job->vt = (uint64_t)vt;
	atomic_store(&job->refcount, 2);
	CHECK(drift_blocking_submit(job) == 0, "blocking submit refused");
	do {
		drift_thread_park(0);
	} while (!atomic_load(&job->completed));
	atomic_exchange(&job->vt_resumed, 1);
	drift_blocking_job_release(job);
}

static int64_t main_stress(void) {
	DriftVt *vt = drift_vt_tls_get();
	for (long i = 0; i < stress_n; i++) {
		one_blocking_job();
		if (queued_entries(vt) != 0) atomic_fetch_add(&stress_stale, 1);
	}
	long stale = atomic_load(&stress_stale);
	CHECK(stale == 0, "%ld of %ld parks returned with a stale run-queue entry", stale, stress_n);
	return 0;
}

static void child_job(void *data) { (void)data; one_blocking_job(); }

static int64_t main_stress_children(void) {
	for (long i = 0; i < stress_n; i++)
		drift_thread_join(spawn_on(drift_exec_default_get(), child_job, NULL));
	return 0;
}

static atomic_int wakers_stop = 0;

static void *waker(void *vt) {
	while (!atomic_load(&wakers_stop)) drift_thread_unpark((uint64_t)vt);
	return NULL;
}

/* Several resumers of one park (completion, deadline timer, cancellation) are
 * normal; two threads that never stop make the overlap frequent. */
static int64_t main_stress_wakers(void) {
	DriftVt *vt = drift_vt_tls_get();
	pthread_t t[2];
	for (int i = 0; i < 2; i++) CHECK(pthread_create(&t[i], NULL, waker, vt) == 0, "pthread_create");
	for (long i = 0; i < stress_n; i++) {
		drift_thread_park(0);
		if (queued_entries(vt) != 0) atomic_fetch_add(&stress_stale, 1);
	}
	atomic_store(&wakers_stop, 1);
	for (int i = 0; i < 2; i++) pthread_join(t[i], NULL);
	long stale = atomic_load(&stress_stale);
	CHECK(stale == 0, "%ld of %ld parks returned with a stale run-queue entry", stale, stress_n);
	return 0;
}

static void child_yields(void *data) {
	(void)data;
	for (int i = 0; i < 4; i++) drift_thread_yield();
}

static int64_t main_stress_carriers(void) {
	uint64_t exec = drift_exec_create(4, 4, 0, 0, 1, 0);
	uint64_t before = atomic_load(&drift_completed_counter);
	long n = 0;
	while (n * 4 < stress_n) {
		uint64_t h[8];
		for (int i = 0; i < 8; i++) h[i] = spawn_on(exec, child_yields, NULL);
		for (int i = 0; i < 8; i++) drift_thread_join(h[i]);
		n += 8;
	}
	uint64_t done = atomic_load(&drift_completed_counter) - before;
	CHECK(done == (uint64_t)n, "%ld children finished %llu times", n, (unsigned long long)done);
	return 0;
}

int main(int argc, char **argv) {
	static const struct { const char *name; int64_t (*fn)(void); int counted; } scenarios[] = {
		{ "park", main_park, 0 },
		{ "park-until", main_park_until, 0 },
		{ "root-exit", main_root_exit, 0 },
		{ "child-exit", main_child_exit, 0 },
		{ "handoff", main_handoff, 0 },
		{ "handoff-direct", main_handoff_direct, 0 },
		{ "stress", main_stress, 1 },
		{ "stress-children", main_stress_children, 1 },
		{ "stress-wakers", main_stress_wakers, 1 },
		{ "stress-carriers", main_stress_carriers, 1 },
	};
	for (size_t i = 0; argc > 1 && i < sizeof(scenarios) / sizeof(scenarios[0]); i++) {
		if (strcmp(argv[1], scenarios[i].name) != 0) continue;
		if (scenarios[i].counted) stress_n = argc > 2 ? atol(argv[2]) : 0;
		if (scenarios[i].counted && stress_n <= 0) break;
		drift_run_main_on_vt(scenarios[i].fn);
		if (atomic_load(&failures)) return 1;
		printf("vt-carrier-handoff %s: ALL-OK\n", argv[1]);
		return 0;
	}
	fprintf(stderr, "usage: %s SCENARIO [COUNT]\n", argv[0]);
	return 2;
}

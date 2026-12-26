/* Whitebox runtime unit test: an executor handle stays usable, and refuses work,
 * after exit has destroyed the executor.
 *
 * This is a TEST-ONLY translation unit: it #includes the runtime source so it can
 * read the executor registry and records directly.  The runtime itself gets no hook
 * for it.
 *
 * Exit destroys executors one at a time, newest first, while the workers of the
 * remaining ones keep running their fibers.  Every scenario uses that order: the
 * target executor is created after the default one, and a fiber on the default
 * executor (destroyed last) holds back until teardown has reached its own executor.
 * From then on the target is certain to be destroyed, and the fiber certain to be
 * allowed to finish, because its worker still has to be joined.
 *
 * Scenarios (argv[1]):
 *   submit         submission to a destroyed executor is refused; the VT is untouched
 *   submit-default submission through the default handle, which exit has cleared
 *   admission      a Block admission waiter returns after its executor is destroyed
 *   home           a fiber is woken after its home executor is destroyed
 *
 * Built and run by lang/tests/driver/test_exec_submit_after_destroy.py.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdatomic.h>
#include <string.h>
#include <unistd.h>

#if defined(__SANITIZE_ADDRESS__)
#define BUILT_WITH_ASAN 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer)
#define BUILT_WITH_ASAN 1
#endif
#endif
#ifndef BUILT_WITH_ASAN
#define BUILT_WITH_ASAN 0
#endif

/* Notice a freed target without touching it, so that the test also fails, and
 * fails the same way every time, without a sanitizer. */
static _Atomic(void *) watched = NULL;
static atomic_int watched_freed = 0;
static void hook_free(void *p) {
	if (p && p == atomic_load(&watched)) atomic_store(&watched_freed, 1);
	free(p);
}
#define free(p) hook_free(p)
#include "posix/thread_runtime.c"
#undef free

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

static DriftExec *target = NULL;
static DriftVt *homed = NULL;        /* home: parked on the target */
static atomic_int late_done = 0;     /* the late fiber reached its end */
static atomic_int main_leaving = 0;
static atomic_int task_ran = 0;
static atomic_int task_dropped = 0;

/* ---- VTs ------------------------------------------------------------------- */
static void drop_nothing(void *data) { (void)data; }
#define BODY(fn) static DriftCallbackVTable fn##_vtable = { .drop = (void *)drop_nothing, .call = (void *)fn }

/* The work whose submission is under test: dropped once, never run. */
static void task_run(void *data) { (void)data; atomic_fetch_add(&task_ran, 1); }
static void task_drop(void *data) { (void)data; atomic_fetch_add(&task_dropped, 1); }
static DriftCallbackVTable task_vtable = { .drop = (void *)task_drop, .call = (void *)task_run };

static uint64_t new_vt(DriftCallbackVTable *vtable) {
	DriftIface cb;
	memset(&cb, 0, sizeof(cb));
	cb.vtable = vtable;
	return drift_thread_spawn(&cb, 0);
}

static DriftVt *spawn_on(uint64_t exec, DriftCallbackVTable *vtable) {
	uint64_t h = new_vt(vtable);
	CHECK(drift_exec_submit(exec, h) == 0, "submit refused");
	return (DriftVt *)h;
}

/* Submit from a fiber and expect a refusal, handled as std.concurrent does. */
static void check_refused(uint64_t exec) {
	uint64_t h = new_vt(&task_vtable);
	uint64_t rc = drift_exec_submit(exec, h);
	CHECK(rc == 1, "submit returned %llu, expected 1 (busy)", (unsigned long long)rc);
	if (rc == 0) return;
	drift_thread_drop(h);
	CHECK(atomic_load(&task_dropped) == 1, "refused task dropped %d times", atomic_load(&task_dropped));
}

/* ---- teardown order -------------------------------------------------------- */
/* Has exit begun to destroy the calling fiber's executor, the default one?  Then
 * the target, which is newer, has been destroyed completely. */
static int target_destroyed(void) {
	DriftExec *own = drift_vt_tls_get()->exec;
	CHECK(own != target, "fiber is not on the default executor");
	pthread_mutex_lock(&drift_exec_registry_mu);
	int reached = own->destroyed;
	pthread_mutex_unlock(&drift_exec_registry_mu);
	return reached;
}

/* The target must still be allocated.  If it is not, using it is undefined: stop
 * here, or under ASan go on, so that ASan can report the access (it does not check
 * the runtime's pthread_mutex_lock, the only one in the admission scenario). */
static void check_target_allocated(void) {
	if (!atomic_load(&watched_freed)) return;
	CHECK(0, "the executor was freed while a fiber can still reach it");
	if (!BUILT_WITH_ASAN) _exit(1);
}

static void new_target(int64_t queue_limit) {
	target = (DriftExec *)drift_exec_create(1, 1, queue_limit, 0, 0, 0);
	atomic_store(&watched, target);
}

/* Start a fiber on the default executor and come back once it runs: exit drops
 * work that has not started. */
static void start_on_default(DriftCallbackVTable *vtable) {
	DriftVt *vt = spawn_on(drift_exec_default_get(), vtable);
	while (!atomic_load(&vt->started)) drift_thread_yield();
}

/* ---- submit / submit-default ------------------------------------------------ */
static void late_submit(void *data) {
	(void)data;
	while (!target_destroyed()) drift_thread_yield();
	check_target_allocated();
	check_refused((uint64_t)target);
	atomic_store(&late_done, 1);
}
BODY(late_submit);
static int64_t main_submit(void) { new_target(4); start_on_default(&late_submit_vtable); return 0; }

static void late_submit_default(void *data) {
	(void)data;
	while (!target_destroyed()) drift_thread_yield();
	check_refused(drift_exec_default_get());
	atomic_store(&late_done, 1);
}
BODY(late_submit_default);
static int64_t main_submit_default(void) { new_target(4); start_on_default(&late_submit_default_vtable); return 0; }

/* ---- admission --------------------------------------------------------------- */
/* Fills the target until exit has closed admission, so the waiter is not admitted. */
static void occupant(void *data) {
	(void)data;
	DriftExec *own = drift_vt_tls_get()->exec;
	for (int closed = 0; !closed; sched_yield()) {
		pthread_mutex_lock(&own->mu);
		closed = own->admission_closed;
		pthread_mutex_unlock(&own->mu);
	}
}
BODY(occupant);

static void admission_waiter(void *data) {
	(void)data;
	check_refused((uint64_t)target);
	atomic_store(&late_done, 1);
}
BODY(admission_waiter);

/* Once the root VT is gone, keep the only default worker busy until the target is
 * destroyed: the waiter, woken before that, gets to run only afterwards. */
static void worker_holder(void *data) {
	(void)data;
	while (!atomic_load(&main_leaving)) drift_thread_yield();
	while (!target_destroyed()) sched_yield();
	check_target_allocated();
}
BODY(worker_holder);

static int64_t main_admission(void) {
	new_target(1);
	DriftVt *occ = spawn_on((uint64_t)target, &occupant_vtable);
	while (!atomic_load(&occ->started)) sched_yield();
	DriftVt *waiter = spawn_on(drift_exec_default_get(), &admission_waiter_vtable);
	while (atomic_load(&waiter->state) != DRIFT_VT_PARKED) drift_thread_yield();
	start_on_default(&worker_holder_vtable);
	atomic_store(&main_leaving, 1);
	return 0;
}

/* ---- home -------------------------------------------------------------------- */
static void parked_at_home(void *data) { (void)data; for (;;) drift_thread_park(0); }
BODY(parked_at_home);

static void late_wake(void *data) {
	(void)data;
	while (!target_destroyed()) drift_thread_yield();
	check_target_allocated();
	drift_thread_unpark((uint64_t)homed);
	CHECK(target->head == NULL && target->queue_len == 0, "a VT was queued on an executor without workers");
	atomic_store(&late_done, 1);
}
BODY(late_wake);

static int64_t main_home(void) {
	new_target(4);
	homed = spawn_on((uint64_t)target, &parked_at_home_vtable);
	while (atomic_load(&homed->state) != DRIFT_VT_PARKED) sched_yield();
	start_on_default(&late_wake_vtable);
	return 0;
}

int main(int argc, char **argv) {
	static const struct { const char *name; int64_t (*fn)(void); } scenarios[] = {
		{ "submit", main_submit },
		{ "submit-default", main_submit_default },
		{ "admission", main_admission },
		{ "home", main_home },
	};
	for (size_t i = 0; argc > 1 && i < sizeof(scenarios) / sizeof(scenarios[0]); i++) {
		if (strcmp(argv[1], scenarios[i].name) != 0) continue;
		drift_run_main_on_vt(scenarios[i].fn);
		CHECK(atomic_load(&late_done), "the late fiber did not finish");
		CHECK(atomic_load(&task_ran) == 0, "a refused task ran");
		if (atomic_load(&failures)) return 1;
		printf("exec-submit-after-destroy %s: ALL-OK\n", argv[1]);
		return 0;
	}
	fprintf(stderr, "usage: %s SCENARIO\n", argv[0]);
	return 2;
}

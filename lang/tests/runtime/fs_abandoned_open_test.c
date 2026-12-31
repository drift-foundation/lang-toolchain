/* vim: set noexpandtab: -*- indent-tabs-mode: t -*- */
/* Whitebox runtime test: the fd of an open that nobody waits for any more is
 * closed once, without the reactor.
 *
 * A pooled OPEN can be abandoned after its worker has looked whether it was
 * (drift_fop_run) and before the worker reports it completed.  The worker then
 * drops the last reference and disposes of the fd.  At exit it may do so after the
 * reactor has been destroyed, so it must not tell the reactor to forget the fd.
 *
 * TEST-ONLY translation unit: it #includes the two runtime sources, puts a barrier
 * between the open and its completion and counts the calls into the reactor.  The
 * barrier opens when the reactor is gone.
 *
 *   PATH CLASS    open PATH, expected to be of file class CLASS (0 pool, 1 reactor)
 *
 * Built and run by lang/tests/driver/test_fs_abandoned_open.py. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "posix/thread_runtime.c"

static atomic_int forget_calls;
void counted_forget_fd(int fd) {
	atomic_fetch_add(&forget_calls, 1);
	drift_reactor_forget_fd(fd);
}
#define drift_reactor_forget_fd counted_forget_fd
#include "posix/fs_runtime.c"
#undef drift_reactor_forget_fd

/* Externs of sibling runtime TUs that this test never reaches. */
void drift_liveness_thread_start(void) {}
void drift_liveness_thread_shutdown(void) {}
char *drift_string_to_cstr(DriftString s) { (void)s; abort(); }
void drift_string_release(DriftString s) { (void)s; }
DriftString drift_string_empty(void) { abort(); }
DriftString drift_string_from_utf8_bytes(const char *data, drift_isize len) { (void)data; (void)len; abort(); }
_Noreturn void drift_contract_fail(const char *what) { (void)what; abort(); }

static const char *path;
static atomic_int opened = 0, opened_fd = -1, opened_class = -1, saw_reactor_gone = 0;

static void open_then_wait(DriftBlockingJob *base) {
	DriftFileOpJob *job = (DriftFileOpJob *)base;
	drift_fop_run(job);
	atomic_store(&opened_fd, (int)job->value);
	atomic_store(&opened_class, job->klass);
	atomic_store(&opened, 1);
	for (int i = 0; i < 1500 && atomic_load(&drift_default_reactor) != 0; i++) usleep(1000);
	atomic_store(&saw_reactor_gone, atomic_load(&drift_default_reactor) == 0);
}

/* What drift_fs_file_op does for OPEN, up to a caller that gives up. */
static int64_t user_main(void) {
	(void)drift_reactor_default_get();
	DriftFileOpJob *job = drift_fop_job_new(DRIFT_FOP_OPEN, -1);
	job->reservation = drift_fop_job_new(DRIFT_FOP_CLOSE, -1);
	job->path = strdup(path);
	job->flags = O_RDONLY;
	job->head.base.job_fn = open_then_wait;
	job->head.base.vt = drift_thread_current_vt_handle();
	atomic_store(&job->head.base.refcount, 2);
	if (drift_blocking_submit(&job->head.base) != 0) return 1;
	while (!atomic_load(&opened)) usleep(1000);
	atomic_store(&job->head.base.expired, 1);
	drift_blocking_job_release(&job->head.base);
	return 0;
}

int main(int argc, char **argv) {
	if (argc != 3) return 2;
	path = argv[1];
	int64_t rc = drift_run_main_on_vt(user_main);
	int fd = atomic_load(&opened_fd);
	int closed = fd >= 0 && fcntl(fd, F_GETFD) < 0 && errno == EBADF;
	printf("rc:%d class:%d reactor gone:%d closed:%d forget calls:%d\n", (int)rc, atomic_load(&opened_class) == atoi(argv[2]),
	       atomic_load(&saw_reactor_gone), closed, atomic_load(&forget_calls));
	return 0;
}

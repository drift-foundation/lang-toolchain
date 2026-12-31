/* Directory walk backing `std.fs.read_dir` and the file operations backing
 * `std.io` files (POSIX), offloaded to the shared blocking-syscall pool so they
 * never block a VT carrier.  See fs_runtime.h for the boundary contracts and
 * posix/blocking_pool.h for the job/refcount model. */
#include "fs_runtime.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <poll.h>
#ifdef __linux__
#include <sys/epoll.h>
#endif

#include "blocking_pool.h"

/* FileKind codes — must match the Drift-side `kind_of` mapping in
 * stdlib/std/fs/fs.drift. */
#define DRIFT_FK_FILE 0
#define DRIFT_FK_DIR 1
#define DRIFT_FK_SYMLINK 2
#define DRIFT_FK_OTHER 3
#define DRIFT_FK_UNKNOWN 4

/* Result status codes (stored on the job by the worker). */
#define DRIFT_FS_STATUS_OK 0
#define DRIFT_FS_STATUS_ERRNO 1
#define DRIFT_FS_STATUS_UTF8 2

/* Negative sentinels returned by drift_fs_read_dir (no handle).  Distinct so
 * callers can tell runtime backpressure / timeout / cancellation apart from an
 * underlying filesystem errno. */
#define DRIFT_FS_RC_ENOMEM (-1)
#define DRIFT_FS_RC_SATURATED (-2)
#define DRIFT_FS_RC_TIMEDOUT (-4)
#define DRIFT_FS_RC_CANCELLED (-5)
#define DRIFT_FS_RC_NOT_RESERVED (-6)  /* RELEASE of an fd without a close reservation */

/* `EILSEQ` on Linux; the label stored as result errno for an invalid-UTF-8
 * filename (the runtime status, not an errno from the kernel). */
#ifndef EILSEQ
#define EILSEQ 84
#endif

typedef struct {
	char *name;       /* owned, UTF-8-validated, NUL-terminated */
	size_t name_len;
	int kind;         /* FileKind code */
} DriftDirEntC;

/* Common head of every job that can sit in the result-handle table: the
 * directory walk (read_dir) and the std.io file operation.  `job_kind` tells
 * the accessors which concrete struct follows. */
#define DRIFT_FS_JOB_READ_DIR 1
#define DRIFT_FS_JOB_FILE_OP 2

typedef struct DriftFsJobHead {
	DriftBlockingJob base;  /* job_fn / destroy_fn / vt / completed / expired / refcount / vt_resumed */
	int job_kind;           /* DRIFT_FS_JOB_* */
	int status;             /* DRIFT_FS_STATUS_* (close-error precedence resolved) */
	int err;                /* errno or EILSEQ */
} DriftFsJobHead;

typedef struct DriftReadDirJob {
	DriftFsJobHead head;    /* must be first */
	char *path;             /* owned copy; freed in destroy_fn */
	DriftDirEntC *entries;  /* C-owned snapshot (status ok); freed in destroy_fn */
	size_t count;
	size_t cap;
} DriftReadDirJob;

/* ---- result-handle table: mutex-protected, generation-tagged --------------
 * Maps an int64 handle to the surviving snapshot so the parked VT can read it
 * out across several accessor calls.  handle = (generation << 32) | slot_index;
 * a stale handle whose generation no longer matches its slot is rejected, so a
 * reused slot can never be addressed by an old handle (use-after-free becomes a
 * deterministic error, not corruption).  Concurrent read_dir() calls share the
 * table under one mutex. */
#define DRIFT_FS_MAX_RESULTS 1024

typedef struct {
	DriftFsJobHead *job;  /* NULL when free */
	uint32_t generation;
} FsResultSlot;

static pthread_mutex_t drift_fs_table_mu = PTHREAD_MUTEX_INITIALIZER;
static FsResultSlot drift_fs_table[DRIFT_FS_MAX_RESULTS];

static int64_t drift_fs_pack(uint32_t slot_index, uint32_t generation) {
	return ((int64_t)generation << 32) | (int64_t)slot_index;
}

/* Register a surviving job; returns a handle >= 1, or -1 if the table is full
 * (the caller then releases the job's VT stake and reports ENOMEM-ish). */
static int64_t drift_fs_table_register(DriftFsJobHead *job) {
	pthread_mutex_lock(&drift_fs_table_mu);
	for (uint32_t i = 0; i < DRIFT_FS_MAX_RESULTS; i++) {
		FsResultSlot *slot = &drift_fs_table[i];
		if (slot->job == NULL) {
			if (slot->generation == 0) {
				slot->generation = 1;  /* generation 0 reserved; handles are >= 1 */
			}
			slot->job = job;
			int64_t handle = drift_fs_pack(i, slot->generation);
			pthread_mutex_unlock(&drift_fs_table_mu);
			return handle;
		}
	}
	pthread_mutex_unlock(&drift_fs_table_mu);
	return -1;
}

/* Resolve a handle under the table mutex; NULL if stale/invalid. */
static DriftFsJobHead *drift_fs_table_lookup_locked(int64_t handle) {
	if (handle < 1) {
		return NULL;
	}
	uint32_t slot_index = (uint32_t)(handle & 0xFFFFFFFF);
	uint32_t generation = (uint32_t)((uint64_t)handle >> 32);
	if (slot_index >= DRIFT_FS_MAX_RESULTS) {
		return NULL;
	}
	FsResultSlot *slot = &drift_fs_table[slot_index];
	if (slot->job == NULL || slot->generation != generation) {
		return NULL;
	}
	return slot->job;
}

/* Remove a handle from the table (bumping its generation) and return the job,
 * or NULL if the handle was already stale/freed (double-free guard). */
static DriftFsJobHead *drift_fs_table_remove(int64_t handle) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftFsJobHead *job = drift_fs_table_lookup_locked(handle);
	if (job != NULL) {
		uint32_t slot_index = (uint32_t)(handle & 0xFFFFFFFF);
		drift_fs_table[slot_index].job = NULL;
		drift_fs_table[slot_index].generation += 1;  /* invalidate the handle */
	}
	pthread_mutex_unlock(&drift_fs_table_mu);
	return job;
}

/* ---- UTF-8 validation (RFC 3629) ------------------------------------------ */
static int drift_fs_is_valid_utf8(const unsigned char *s, size_t len) {
	size_t i = 0;
	while (i < len) {
		unsigned char c = s[i];
		if (c < 0x80) {
			i += 1;
		} else if ((c & 0xE0) == 0xC0) {
			if (i + 1 >= len || (s[i + 1] & 0xC0) != 0x80 || c < 0xC2) {
				return 0;
			}
			i += 2;
		} else if ((c & 0xF0) == 0xE0) {
			if (i + 2 >= len || (s[i + 1] & 0xC0) != 0x80 ||
			    (s[i + 2] & 0xC0) != 0x80) {
				return 0;
			}
			if (c == 0xE0 && s[i + 1] < 0xA0) { return 0; }  /* overlong */
			if (c == 0xED && s[i + 1] >= 0xA0) { return 0; }  /* surrogate */
			i += 3;
		} else if ((c & 0xF8) == 0xF0) {
			if (i + 3 >= len || (s[i + 1] & 0xC0) != 0x80 ||
			    (s[i + 2] & 0xC0) != 0x80 || (s[i + 3] & 0xC0) != 0x80) {
				return 0;
			}
			if (c == 0xF0 && s[i + 1] < 0x90) { return 0; }            /* overlong */
			if (c > 0xF4 || (c == 0xF4 && s[i + 1] >= 0x90)) { return 0; } /* > U+10FFFF */
			i += 4;
		} else {
			return 0;
		}
	}
	return 1;
}

static int drift_fs_classify(mode_t mode) {
	if (S_ISLNK(mode)) { return DRIFT_FK_SYMLINK; }
	if (S_ISDIR(mode)) { return DRIFT_FK_DIR; }
	if (S_ISREG(mode)) { return DRIFT_FK_FILE; }
	return DRIFT_FK_OTHER;
}

static void drift_fs_entries_free(DriftReadDirJob *job) {
	if (job->entries) {
		for (size_t i = 0; i < job->count; i++) {
			free(job->entries[i].name);
		}
		free(job->entries);
		job->entries = NULL;
	}
	job->count = 0;
	job->cap = 0;
}

/* Sets job->status/err and discards any partial snapshot. */
static void drift_fs_set_error(DriftReadDirJob *job, int status, int err) {
	drift_fs_entries_free(job);
	job->head.status = status;
	job->head.err = err;
}

/* Test-only: number of walks that have ENTERED a pool worker (incremented before
 * the artificial stall).  A saturation regression uses this as a worker-entry
 * barrier — waiting until all N pool workers are busy — so the admitted count is
 * deterministic rather than dependent on worker dequeue timing.  Read via the
 * drift_fs_test_walk_entries() boundary. */
static atomic_int drift_fs_walk_entries;

int64_t drift_fs_test_walk_entries(void) {
	return (int64_t)atomic_load(&drift_fs_walk_entries);
}

/* The actual walk: open -> enumerate -> validate -> fstatat -> close, resolving
 * the single final outcome (incl. close-error precedence) onto the job.  Runs on
 * a pool worker (off-carrier) or inline on the main thread. */
static void drift_fs_do_walk(DriftReadDirJob *job) {
	atomic_fetch_add(&drift_fs_walk_entries, 1);
	/* Test-only artificial stall (portable NFS-stall proxy for regressions). */
	const char *stall = getenv("DRIFT_FS_TEST_STALL_MS");
	if (stall && *stall) {
		long ms = atol(stall);
		if (ms > 0) {
			struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
			nanosleep(&ts, NULL);
		}
	}

	/* Test-only deterministic fault injection (for the error-semantics
	 * regressions): force a specific entry's fstatat to "fail" (-> Unknown),
	 * force a readdir failure with a given errno after the first entry, and/or
	 * force a closedir failure with a given errno.  Together these pin the
	 * per-entry-degrade, read-error-wins-over-close, and close-only-rejects
	 * behaviours without needing a real broken filesystem. */
	const char *fstatat_fail_name = getenv("DRIFT_FS_TEST_FSTATAT_FAIL_NAME");
	const char *readdir_fail_env = getenv("DRIFT_FS_TEST_READDIR_FAIL_ERRNO");
	int readdir_fail_errno = (readdir_fail_env && *readdir_fail_env) ? atoi(readdir_fail_env) : 0;
	const char *close_fail_env = getenv("DRIFT_FS_TEST_CLOSE_FAIL_ERRNO");
	int close_fail_errno = (close_fail_env && *close_fail_env) ? atoi(close_fail_env) : 0;

	DIR *dir = opendir(job->path);
	if (dir == NULL) {
		drift_fs_set_error(job, DRIFT_FS_STATUS_ERRNO, errno);
		return;
	}
	int dfd = dirfd(dir);

	int read_status = DRIFT_FS_STATUS_OK;
	int read_err = 0;
	for (;;) {
		errno = 0;
		struct dirent *de = readdir(dir);
		if (de == NULL) {
			if (errno != 0) {
				read_status = DRIFT_FS_STATUS_ERRNO;
				read_err = errno;
			}
			break;
		}
		if (de->d_name[0] == '.' &&
		    (de->d_name[1] == '\0' ||
		     (de->d_name[1] == '.' && de->d_name[2] == '\0'))) {
			continue;  /* skip "." and ".." */
		}
		size_t nlen = strlen(de->d_name);
		if (!drift_fs_is_valid_utf8((const unsigned char *)de->d_name, nlen)) {
			read_status = DRIFT_FS_STATUS_UTF8;
			read_err = EILSEQ;
			break;
		}

		int kind;
		struct stat st;
		if (fstatat(dfd, de->d_name, &st, AT_SYMLINK_NOFOLLOW) != 0) {
			kind = DRIFT_FK_UNKNOWN;  /* per-entry failure degrades, never fails the call */
		} else {
			kind = drift_fs_classify(st.st_mode);
		}
		if (fstatat_fail_name && strcmp(de->d_name, fstatat_fail_name) == 0) {
			kind = DRIFT_FK_UNKNOWN;  /* test hook: simulate this entry's fstatat failing */
		}

		if (job->count == job->cap) {
			size_t ncap = job->cap ? job->cap * 2 : 16;
			DriftDirEntC *grown = realloc(job->entries, ncap * sizeof(DriftDirEntC));
			if (!grown) {
				read_status = DRIFT_FS_STATUS_ERRNO;
				read_err = ENOMEM;
				break;
			}
			job->entries = grown;
			job->cap = ncap;
		}
		char *namecopy = malloc(nlen + 1);
		if (!namecopy) {
			read_status = DRIFT_FS_STATUS_ERRNO;
			read_err = ENOMEM;
			break;
		}
		memcpy(namecopy, de->d_name, nlen + 1);
		job->entries[job->count].name = namecopy;
		job->entries[job->count].name_len = nlen;
		job->entries[job->count].kind = kind;
		job->count++;

		if (readdir_fail_errno) {
			/* Test hook: simulate a readdir failure mid-scan (after a partial
			 * snapshot exists) so the read-error-vs-close-error precedence and
			 * the no-partial-snapshot guarantee are exercised. */
			read_status = DRIFT_FS_STATUS_ERRNO;
			read_err = readdir_fail_errno;
			break;
		}
	}

	int close_rc = closedir(dir);  /* always close */
	int close_errno = errno;
	if (close_fail_errno) {
		close_rc = -1;  /* test hook: simulate closedir failure */
		close_errno = close_fail_errno;
	}

	/* Close-error precedence: read/validate error wins; else a close failure
	 * is the error; else success.  Never hand back a snapshot after a close
	 * failure. */
	if (read_status != DRIFT_FS_STATUS_OK) {
		drift_fs_set_error(job, read_status, read_err);
	} else if (close_rc != 0) {
		drift_fs_set_error(job, DRIFT_FS_STATUS_ERRNO, close_errno);
	} else {
		job->head.status = DRIFT_FS_STATUS_OK;
		job->head.err = 0;
	}
}

static void drift_fs_read_dir_job_fn(DriftBlockingJob *base) {
	drift_fs_do_walk((DriftReadDirJob *)base);
}

static void drift_fs_read_dir_job_destroy(DriftBlockingJob *base) {
	DriftReadDirJob *job = (DriftReadDirJob *)base;
	drift_fs_entries_free(job);
	free(job->path);
	free(job);
}

static int64_t drift_fs_monotonic_ms(void) {
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
		return 0;
	}
	return (int64_t)(ts.tv_sec * 1000LL + ts.tv_nsec / 1000000LL);
}

static int64_t drift_fs_rc_without_slot(DriftFsJobHead *head);

/* Submit `job` (refcount already 2, vt set) and park the calling VT until the
 * worker completes it, the deadline passes or the VT is cancelled.  Returns a
 * result handle >= 1 on completion, or a negative sentinel.  On completion
 * `on_complete` (may be NULL) runs on the VT once the handle is registered.
 *
 * A wake that is none of the three (a stale token, a reactor event left over
 * from an earlier wait) re-parks rather than reporting a premature timeout; the
 * deadline timer is re-armed on every re-park because some reactor paths drop
 * all of a woken VT's timers. */
static int64_t drift_fs_submit_and_park(DriftFsJobHead *job, uint64_t vt, int64_t deadline_ms,
                                        void (*on_complete)(DriftFsJobHead *job)) {
	if (deadline_ms > 0) {
		drift_reactor_register_timer((uint64_t)deadline_ms, vt);
	}
	for (;;) {
		drift_thread_park(0);
		if (atomic_load(&job->base.completed)) {
			break;
		}
		if (drift_thread_is_cancelled()) {
			break;
		}
		if (deadline_ms > 0 && drift_fs_monotonic_ms() >= deadline_ms) {
			break;
		}
		if (deadline_ms > 0) {
			drift_reactor_register_timer((uint64_t)deadline_ms, vt);
		}
	}
	atomic_exchange(&job->base.vt_resumed, 1);  /* claim this VT's wakeup */

	if (atomic_load(&job->base.completed)) {
		if (deadline_ms > 0) {
			drift_reactor_cancel_vt_timers(vt);
		}
		int64_t handle = drift_fs_table_register(job);
		if (handle < 0) {
			handle = drift_fs_rc_without_slot(job);
			drift_blocking_job_release(&job->base);  /* table full */
			return handle;
		}
		if (on_complete != NULL) {
			on_complete(job);
		}
		return handle;  /* VT keeps its stake until fs_result_free */
	}
	/* Woken with the job not yet complete — abandon it.  Drop the VT stake;
	 * the worker frees the job's memory when its in-flight syscall finally
	 * returns, and the VT never touches the job again.  Distinguish
	 * cancellation (the VT was cancelled) from a plain deadline timeout so the
	 * caller gets the right error kind. */
	int cancelled = drift_thread_is_cancelled() ? 1 : 0;
	atomic_store(&job->base.expired, 1);
	drift_blocking_job_release(&job->base);
	/* Cancel our deadline timer so it cannot fire late and deposit a stale wake
	 * for the caller's next park (on the timeout path it already fired; on the
	 * cancel path it is still pending). */
	if (deadline_ms > 0) {
		drift_reactor_cancel_vt_timers(vt);
	}
	return cancelled ? DRIFT_FS_RC_CANCELLED : DRIFT_FS_RC_TIMEDOUT;
}

int64_t drift_fs_read_dir(DriftString path_in, int64_t deadline_ms) {
	/* `path_in` arrives with a transferred refcount; release the stake here. */
	DRIFT_OWNED_STRING DriftString path = path_in;
	char *cpath = drift_string_to_cstr(path);
	if (cpath == NULL) {
		return DRIFT_FS_RC_ENOMEM;
	}

	DriftReadDirJob *job = calloc(1, sizeof(DriftReadDirJob));
	if (!job) {
		free(cpath);
		return DRIFT_FS_RC_ENOMEM;
	}
	job->head.base.job_fn = drift_fs_read_dir_job_fn;
	job->head.base.destroy_fn = drift_fs_read_dir_job_destroy;
	job->head.job_kind = DRIFT_FS_JOB_READ_DIR;
	job->path = cpath;

	uint64_t vt = drift_thread_current_vt_handle();
	if (vt == 0) {
		/* Main thread (not a carrier): run inline, no pool, refcount = 1. */
		atomic_store(&job->head.base.refcount, 1);
		drift_fs_do_walk(job);
		int64_t handle = drift_fs_table_register(&job->head);
		if (handle < 0) {
			drift_blocking_job_release(&job->head.base);  /* table full: drop it */
			return DRIFT_FS_RC_ENOMEM;
		}
		return handle;
	}

	/* VT path: submit to the shared blocking pool and park. */
	job->head.base.vt = vt;
	atomic_store(&job->head.base.refcount, 2);  /* VT stake + worker stake */
	if (drift_blocking_submit(&job->head.base) != 0) {
		/* Not submitted: no worker stake; free directly. */
		free(job->path);
		free(job);
		return DRIFT_FS_RC_SATURATED;
	}
	return drift_fs_submit_and_park(&job->head, vt, deadline_ms, NULL);
}

/* ===== std.io file operations ==============================================
 * See fs_runtime.h ("std.io file operations") for the boundary contract. */

#define DRIFT_FOP_OPEN 1
#define DRIFT_FOP_READ 2
#define DRIFT_FOP_WRITE 3
#define DRIFT_FOP_CLOSE 4
#define DRIFT_FOP_FIFO_OPEN 5
#define DRIFT_FOP_FIFO_PROBE 6
#define DRIFT_FOP_CLASSIFY 7
#define DRIFT_FOP_RELEASE 8

/* File classes — must match the Drift-side constants in std/io/io.drift. */
#define DRIFT_FILE_CLASS_POOL 0
#define DRIFT_FILE_CLASS_REACTOR 1
#define DRIFT_FILE_CLASS_FIFO 2

/* FIFO_PROBE readiness bits. */
#define DRIFT_FIFO_PROBE_IN 1
#define DRIFT_FIFO_PROBE_HUP 2
#define DRIFT_FIFO_PROBE_ERR 4

extern void drift_reactor_forget_fd(int fd);

typedef struct DriftFileOpJob {
	DriftFsJobHead head;  /* must be first */
	int op;               /* DRIFT_FOP_* */
	int fd;               /* caller's fd (CLOSE closes it; CLASSIFY/FIFO_PROBE inspect it) */
	int dupfd;            /* READ/WRITE: the job's own dup of fd; -1 once closed */
	char *path;           /* OPEN/FIFO_OPEN: owned C copy */
	int flags;
	int mode;
	unsigned char *buf;   /* READ: landing buffer; WRITE: copy of the caller's bytes */
	size_t len;
	int64_t value;        /* fd (OPEN/FIFO_OPEN/CLASSIFY), byte count, probe mask */
	int klass;            /* DRIFT_FILE_CLASS_* (OPEN/FIFO_OPEN/CLASSIFY; CLOSE: of the fd it closes) */
	int handed_over;      /* 1 once the VT has taken the result (owns an opened fd) */
	int resolved;         /* 1 if the outcome was decided at submit (nothing to run) */
	struct DriftFileOpJob *reservation; /* OPEN/FIFO_OPEN/CLASSIFY: the job that will close the fd */
	struct DriftFileOpJob *next_reserved; /* a CLOSE job kept in drift_fs_reserved */
} DriftFileOpJob;

/* ---- close reservations ----------------------------------------------------
 * The CLOSE job of every fd that std.io holds, allocated before the fd was
 * opened and keyed by it.  Chained through the jobs themselves, so entering one
 * cannot fail.  At most one per fd number: an entry that is still there when the
 * number comes back belongs to an fd that was closed by other means. */
#define DRIFT_FS_RESERVED_BUCKETS 1024

static pthread_mutex_t drift_fs_reserved_mu = PTHREAD_MUTEX_INITIALIZER;
static DriftFileOpJob *drift_fs_reserved[DRIFT_FS_RESERVED_BUCKETS];

static DriftFileOpJob *drift_fs_reservation_unlink_locked(int fd) {
	DriftFileOpJob **link = &drift_fs_reserved[(unsigned)fd % DRIFT_FS_RESERVED_BUCKETS];
	while (*link != NULL && (*link)->fd != fd) {
		link = &(*link)->next_reserved;
	}
	DriftFileOpJob *job = *link;
	if (job != NULL) {
		*link = job->next_reserved;
		job->next_reserved = NULL;
	}
	return job;
}

/* Remove and return the reservation of `fd`; NULL if there is none. */
static DriftFileOpJob *drift_fs_reservation_take(int fd) {
	pthread_mutex_lock(&drift_fs_reserved_mu);
	DriftFileOpJob *job = drift_fs_reservation_unlink_locked(fd);
	pthread_mutex_unlock(&drift_fs_reserved_mu);
	return job;
}

/* Keep `job` as the reservation of job->fd. */
static void drift_fs_reservation_put(DriftFileOpJob *job) {
	pthread_mutex_lock(&drift_fs_reserved_mu);
	DriftFileOpJob *stale = drift_fs_reservation_unlink_locked(job->fd);
	DriftFileOpJob **bucket = &drift_fs_reserved[(unsigned)job->fd % DRIFT_FS_RESERVED_BUCKETS];
	job->next_reserved = *bucket;
	*bucket = job;
	pthread_mutex_unlock(&drift_fs_reserved_mu);
	free(stale);
}

/* Test-only: number of file-op jobs that have entered job_fn (a worker-entry
 * barrier for the saturation regression, like drift_fs_walk_entries). */
static atomic_int drift_fs_file_op_entries;

int64_t drift_fs_test_file_op_entries(void) {
	return (int64_t)atomic_load(&drift_fs_file_op_entries);
}

/* Test-only artificial stall before a pooled file syscall (a portable stand-in
 * for a stalled NFS/FUSE file).  DRIFT_IO_TEST_STALL_MS gives the stall;
 * DRIFT_IO_TEST_STALL_OPS optionally restricts it to some ops by letter
 * (o=open r=read w=write c=close); unset or empty means every pooled op. */
static void drift_fs_file_op_test_stall(int op) {
	const char *stall = getenv("DRIFT_IO_TEST_STALL_MS");
	if (!stall || !*stall) {
		return;
	}
	long ms = atol(stall);
	if (ms <= 0) {
		return;
	}
	const char *ops = getenv("DRIFT_IO_TEST_STALL_OPS");
	if (ops && *ops) {
		char letter = op == DRIFT_FOP_OPEN ? 'o' : op == DRIFT_FOP_READ ? 'r' : op == DRIFT_FOP_WRITE ? 'w' : 'c';
		if (strchr(ops, letter) == NULL) {
			return;
		}
	}
	struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
	nanosleep(&ts, NULL);
}

static void drift_fs_set_nonblocking(int fd) {
	int fl = fcntl(fd, F_GETFL, 0);
	if (fl >= 0 && !(fl & O_NONBLOCK)) {
		(void)fcntl(fd, F_SETFL, fl | O_NONBLOCK);
	}
}

/* Decide how std.io drives an open fd.  Regular files, block devices and
 * directories (and, off Linux, everything) go through the blocking pool.  On
 * Linux a FIFO, and any other fd the reactor (epoll) accepts, is made
 * nonblocking and driven by the reactor; a character device epoll refuses
 * (EPERM, e.g. /dev/null) stays on the pool.  fstat on an open fd and the
 * epoll probe do not wait on the filesystem. */
static int drift_fs_classify_fd(int fd) {
	struct stat st;
	if (fstat(fd, &st) != 0) {
		return DRIFT_FILE_CLASS_POOL;
	}
	if (S_ISREG(st.st_mode) || S_ISBLK(st.st_mode) || S_ISDIR(st.st_mode)) {
		return DRIFT_FILE_CLASS_POOL;
	}
#ifdef __linux__
	if (S_ISFIFO(st.st_mode)) {
		drift_fs_set_nonblocking(fd);
		return DRIFT_FILE_CLASS_FIFO;
	}
	int ep = epoll_create1(EPOLL_CLOEXEC);
	if (ep < 0) {
		return DRIFT_FILE_CLASS_POOL;
	}
	struct epoll_event ev;
	memset(&ev, 0, sizeof(ev));
	ev.events = EPOLLIN | EPOLLOUT;
	int rc = epoll_ctl(ep, EPOLL_CTL_ADD, fd, &ev);
	close(ep);
	if (rc != 0) {
		return DRIFT_FILE_CLASS_POOL;
	}
	drift_fs_set_nonblocking(fd);
	return DRIFT_FILE_CLASS_REACTOR;
#else
	return DRIFT_FILE_CLASS_POOL;
#endif
}

static void drift_fop_set_errno(DriftFileOpJob *job, int err) {
	job->head.status = DRIFT_FS_STATUS_ERRNO;
	job->head.err = err;
	job->value = -1;
}

static void drift_fop_do_open(DriftFileOpJob *job) {
#ifdef __linux__
	/* A FIFO is never opened here: a blocking open would wait for the peer on
	 * this worker.  Report it unopened; the VT opens it nonblocking. */
	struct stat st;
	if (stat(job->path, &st) == 0 && S_ISFIFO(st.st_mode)) {
		job->value = -1;
		job->klass = DRIFT_FILE_CLASS_FIFO;
		return;
	}
#endif
	int fd;
	do {
		fd = open(job->path, job->flags, (mode_t)job->mode);
	} while (fd < 0 && errno == EINTR);
	if (fd < 0) {
		drift_fop_set_errno(job, errno);
		return;
	}
	job->value = fd;
	job->klass = drift_fs_classify_fd(fd);
}

/* FIFO_OPEN: nonblocking open on the calling VT.  A read end returns at once;
 * a write end with no reader fails with ENXIO (the caller retries). */
static void drift_fop_do_fifo_open(DriftFileOpJob *job) {
	int fd;
	do {
		fd = open(job->path, job->flags | O_NONBLOCK, (mode_t)job->mode);
	} while (fd < 0 && errno == EINTR);
	if (fd < 0) {
		drift_fop_set_errno(job, errno);
		return;
	}
	job->value = fd;
	job->klass = drift_fs_classify_fd(fd);
	if (job->klass == DRIFT_FILE_CLASS_POOL) {
		/* The path stopped being a FIFO between stat and open: drive it like
		 * any pooled file (blocking mode). */
		int fl = fcntl(fd, F_GETFL, 0);
		if (fl >= 0) {
			(void)fcntl(fd, F_SETFL, fl & ~O_NONBLOCK);
		}
	}
}

static void drift_fop_do_fifo_probe(DriftFileOpJob *job) {
	int64_t mask = DRIFT_FIFO_PROBE_HUP;
#ifdef __linux__
	struct pollfd p;
	p.fd = job->fd;
	p.events = POLLIN;
	p.revents = 0;
	int rc;
	do {
		rc = poll(&p, 1, 0);
	} while (rc < 0 && errno == EINTR);
	if (rc < 0) {
		drift_fop_set_errno(job, errno);
		return;
	}
	mask = 0;
	if (p.revents & POLLIN) { mask |= DRIFT_FIFO_PROBE_IN; }
	if (p.revents & POLLHUP) { mask |= DRIFT_FIFO_PROBE_HUP; }
	if (p.revents & (POLLERR | POLLNVAL)) { mask |= DRIFT_FIFO_PROBE_ERR; }
#endif
	job->value = mask;
}

static void drift_fop_do_close(DriftFileOpJob *job) {
	int rc = close(job->fd);
	/* On Linux close() releases the fd even when it reports EINTR; the
	 * number must never be closed again, so EINTR counts as closed. */
	if (rc != 0 && errno != EINTR) {
		drift_fop_set_errno(job, errno);
	} else {
		job->value = 0;
	}
}

/* Runs the operation (on a pool worker for OPEN/READ/WRITE/CLOSE from a VT,
 * inline otherwise).  Never touches Drift memory: READ lands in job->buf,
 * WRITE sends job->buf, READ/WRITE use the job's own dup of the fd. */
static void drift_fop_run(DriftFileOpJob *job) {
	switch (job->op) {
	case DRIFT_FOP_FIFO_OPEN:
		drift_fop_do_fifo_open(job);
		return;
	case DRIFT_FOP_FIFO_PROBE:
		drift_fop_do_fifo_probe(job);
		return;
	case DRIFT_FOP_CLASSIFY:
		job->value = job->fd;
		job->klass = drift_fs_classify_fd(job->fd);
		return;
	default:
		break;
	}

	if (job->op == DRIFT_FOP_CLOSE && job->klass != DRIFT_FILE_CLASS_POOL) {
		drift_fop_do_close(job);
		return;
	}

	atomic_fetch_add(&drift_fs_file_op_entries, 1);
	/* Abandoned while still queued: skip the syscall.  CLOSE always runs (the
	 * caller has given up the fd number and nobody else will close it). */
	int skip = (job->op != DRIFT_FOP_CLOSE) && atomic_load(&job->head.base.expired);
	if (!skip) {
		drift_fs_file_op_test_stall(job->op);
	}
	switch (job->op) {
	case DRIFT_FOP_OPEN:
		if (skip) {
			job->value = -1;
			break;
		}
		drift_fop_do_open(job);
		/* Abandoned while the open ran: nobody will take the fd. */
		if (job->head.status == DRIFT_FS_STATUS_OK && job->value >= 0 && atomic_load(&job->head.base.expired)) {
			close((int)job->value);
			job->value = -1;
		}
		break;
	case DRIFT_FOP_READ: {
		if (!skip) {
			ssize_t n;
			do {
				n = read(job->dupfd, job->buf, job->len);
			} while (n < 0 && errno == EINTR);
			if (n < 0) {
				drift_fop_set_errno(job, errno);
			} else {
				job->value = (int64_t)n;
			}
		}
		break;
	}
	case DRIFT_FOP_WRITE: {
		if (!skip) {
			ssize_t n;
			do {
				n = write(job->dupfd, job->buf, job->len);
			} while (n < 0 && errno == EINTR);
			if (n < 0) {
				drift_fop_set_errno(job, errno);
			} else {
				job->value = (int64_t)n;
			}
		}
		break;
	}
	case DRIFT_FOP_CLOSE:
		drift_fop_do_close(job);
		break;
	default:
		drift_fop_set_errno(job, EINVAL);
		break;
	}
	/* The worker (not destroy_fn, which may run on the VT) closes the dup:
	 * closing can flush on NFS. */
	if (job->dupfd >= 0) {
		close(job->dupfd);
		job->dupfd = -1;
	}
}

static void drift_fop_job_fn(DriftBlockingJob *base) {
	drift_fop_run((DriftFileOpJob *)base);
}

static void drift_fop_release_job(DriftFileOpJob *job);

static void drift_fop_job_destroy(DriftBlockingJob *base) {
	DriftFileOpJob *job = (DriftFileOpJob *)base;
	/* Only reached with an open dup when job_fn never ran (not submitted, or
	 * drained from the queue at shutdown). */
	if (job->dupfd >= 0) {
		close(job->dupfd);
	}
	/* An open whose fd never reached the caller: abandoned in the window after
	 * the worker's own expired check, or no free result slot.  This may be the
	 * VT, so a close that can wait goes to a worker.  It may also be a worker
	 * that outlives the reactor at exit, so the reactor must not be touched; it
	 * cannot watch an fd that nobody was given. */
	if ((job->op == DRIFT_FOP_OPEN || job->op == DRIFT_FOP_FIFO_OPEN) && !job->handed_over && job->head.status == DRIFT_FS_STATUS_OK && job->value >= 0) {
		job->reservation->fd = (int)job->value;
		job->reservation->klass = job->klass;
		drift_fop_release_job(job->reservation);
		job->reservation = NULL;
	}
	free(job->path);
	free(job->buf);
	free(job->reservation);  /* no fd was opened */
	free(job);
}

/* The caller gets the result: it owns the fd of an open from here on, and the
 * reservation can be found by that fd. */
static void drift_fop_mark_handed_over(DriftFsJobHead *head) {
	DriftFileOpJob *job = (DriftFileOpJob *)head;
	job->handed_over = 1;
	DriftFileOpJob *reservation = job->reservation;
	if (reservation != NULL && job->head.status == DRIFT_FS_STATUS_OK && job->value >= 0) {
		job->reservation = NULL;
		reservation->fd = (int)job->value;
		reservation->klass = job->klass;
		drift_fs_reservation_put(reservation);
	}
}

/* What drift_fs_file_op / drift_fs_read_dir return for a finished job whose
 * result found no free slot.  A close that succeeded is not an error. */
static int64_t drift_fs_rc_without_slot(DriftFsJobHead *head) {
	if (head->job_kind == DRIFT_FS_JOB_FILE_OP && ((DriftFileOpJob *)head)->op == DRIFT_FOP_CLOSE && head->status == DRIFT_FS_STATUS_OK) {
		return 0;
	}
	return DRIFT_FS_RC_ENOMEM;
}

static DriftFileOpJob *drift_fop_job_new(int op, int fd) {
	DriftFileOpJob *job = calloc(1, sizeof(DriftFileOpJob));
	if (job != NULL) {
		job->head.base.job_fn = drift_fop_job_fn;
		job->head.base.destroy_fn = drift_fop_job_destroy;
		job->head.job_kind = DRIFT_FS_JOB_FILE_OP;
		job->head.status = DRIFT_FS_STATUS_OK;
		job->op = op;
		job->fd = fd;
		job->dupfd = -1;
		job->value = -1;
		job->klass = DRIFT_FILE_CLASS_POOL;
	}
	return job;
}

/* Hand over the close of an fd whose CLOSE job `job` was reserved with it.  Must
 * stay free of anything that can wait on a filesystem, park or allocate, and of
 * the reactor (see drift_fop_job_destroy). */
static void drift_fop_release_job(DriftFileOpJob *job) {
	atomic_store(&job->head.base.refcount, 1);  /* the worker's stake only */
	atomic_store(&job->head.base.expired, 1);   /* nobody to wake */
	if (job->klass == DRIFT_FILE_CLASS_POOL && drift_blocking_submit_release(&job->head.base) == 0) {
		return;
	}
	/* The close of a reactor-driven fd does not wait.  Any other gets here only
	 * once the carriers are gone (see drift_blocking_submit_release). */
	drift_fop_run(job);
	drift_blocking_job_release(&job->head.base);
}

/* RELEASE: see fs_runtime.h. */
static int64_t drift_fop_release(int fd) {
	DriftFileOpJob *job = drift_fs_reservation_take(fd);
	if (job == NULL) {
		return DRIFT_FS_RC_NOT_RESERVED;
	}
	if (job->klass != DRIFT_FILE_CLASS_POOL) {
		drift_reactor_forget_fd(fd);  /* it may watch the fd */
	}
	drift_fop_release_job(job);
	return 0;
}

int64_t drift_fs_file_op(int64_t op, int64_t fd, DriftString path_in, void *buf, int64_t len,
                         int64_t flags, int64_t mode, int64_t deadline_ms) {
	/* `path_in` arrives with a transferred refcount; release the stake here. */
	DRIFT_OWNED_STRING DriftString path = path_in;
	if (op == DRIFT_FOP_RELEASE) {
		return drift_fop_release((int)fd);
	}
	DriftFileOpJob *job = NULL;
	int reserved = 0;
	if (op == DRIFT_FOP_CLOSE) {
		job = drift_fs_reservation_take((int)fd);
		reserved = job != NULL;
	}
	if (!job) {
		job = drift_fop_job_new((int)op, (int)fd);
	}
	if (!job) {
		return DRIFT_FS_RC_ENOMEM;
	}
	job->flags = (int)flags;
	job->mode = (int)mode;
	job->len = len > 0 ? (size_t)len : 0;
	if (op == DRIFT_FOP_OPEN || op == DRIFT_FOP_FIFO_OPEN || (op == DRIFT_FOP_CLASSIFY && fd >= 0)) {
		/* Whatever the later close needs, a worker included, is there before
		 * the fd is taken. */
		job->reservation = drift_blocking_release_ready() ? drift_fop_job_new(DRIFT_FOP_CLOSE, -1) : NULL;
		if (!job->reservation) {
			free(job);
			return DRIFT_FS_RC_ENOMEM;
		}
	}

	switch (job->op) {
	case DRIFT_FOP_OPEN:
	case DRIFT_FOP_FIFO_OPEN:
		job->path = drift_string_to_cstr(path);
		if (job->path == NULL) {
			free(job->reservation);
			free(job);
			return DRIFT_FS_RC_ENOMEM;
		}
		break;
	case DRIFT_FOP_READ:
	case DRIFT_FOP_WRITE:
		/* The job owns its fd: a dup taken now, on the VT (dup never waits),
		 * so an operation that runs after the caller abandoned it, closed the
		 * file and reused the number can only touch the original file. */
		job->dupfd = fd >= 0 ? fcntl((int)fd, F_DUPFD_CLOEXEC, 0) : -1;
		if (job->dupfd < 0) {
			drift_fop_set_errno(job, fd >= 0 ? errno : EBADF);
			job->resolved = 1;
			break;
		}
		/* The job owns its buffer: READ lands here and is copied out by
		 * drift_fs_result_copy_into; WRITE copies the caller's bytes now, so
		 * the caller's buffer may be dropped or reused after an abandon. */
		job->buf = malloc(job->len > 0 ? job->len : 1);
		if (job->buf == NULL) {
			drift_fop_set_errno(job, ENOMEM);
			job->resolved = 1;
			break;
		}
		if (job->op == DRIFT_FOP_WRITE && job->len > 0) {
			memcpy(job->buf, buf, job->len);
		}
		break;
	case DRIFT_FOP_CLOSE:
		/* Drop any reactor watch BEFORE the number is freed (see
		 * drift_io_close). */
		if (fd >= 0) {
			drift_reactor_forget_fd((int)fd);
		}
		break;
	case DRIFT_FOP_FIFO_PROBE:
	case DRIFT_FOP_CLASSIFY:
		break;
	default:
		drift_fop_set_errno(job, EINVAL);
		job->resolved = 1;
		break;
	}

	uint64_t vt = drift_thread_current_vt_handle();
	int pooled = (job->op == DRIFT_FOP_OPEN || job->op == DRIFT_FOP_READ || job->op == DRIFT_FOP_WRITE || (job->op == DRIFT_FOP_CLOSE && job->klass == DRIFT_FILE_CLASS_POOL));
	if (job->resolved || !pooled || vt == 0) {
		/* Decided at submit, an inline-only op (nonblocking FIFO open, FIFO
		 * probe, classification, close of a reactor-driven fd), or off-VT (not
		 * a carrier): run here, refcount = 1. */
		atomic_store(&job->head.base.refcount, 1);
		/* CLASSIFY may make the fd nonblocking.  Take the slot for its result
		 * first, so that a failure leaves the caller's fd as it was. */
		int slot_first = job->op == DRIFT_FOP_CLASSIFY;
		int64_t handle = slot_first ? drift_fs_table_register(&job->head) : 0;
		if (!job->resolved && handle >= 0) {
			drift_fop_run(job);
		}
		if (!slot_first) {
			handle = drift_fs_table_register(&job->head);
		}
		if (handle < 0) {
			/* Nobody takes an opened fd: destroy closes it. */
			handle = drift_fs_rc_without_slot(&job->head);
			drift_blocking_job_release(&job->head.base);
			return handle;
		}
		drift_fop_mark_handed_over(&job->head);
		return handle;
	}

	job->head.base.vt = vt;
	atomic_store(&job->head.base.refcount, 2);  /* VT stake + worker stake */
	if (drift_blocking_submit(&job->head.base) != 0) {
		/* Not submitted: nothing was attempted (a CLOSE leaves the fd open and
		 * reserved, so the caller may close or release it later). */
		if (reserved) {
			drift_fs_reservation_put(job);
		} else {
			drift_fop_job_destroy(&job->head.base);
		}
		return DRIFT_FS_RC_SATURATED;
	}
	return drift_fs_submit_and_park(&job->head, vt, deadline_ms, drift_fop_mark_handed_over);
}

int64_t drift_fs_result_status(int64_t handle) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftFsJobHead *job = drift_fs_table_lookup_locked(handle);
	int status = (job != NULL) ? job->status : DRIFT_FS_STATUS_ERRNO;
	pthread_mutex_unlock(&drift_fs_table_mu);
	return (int64_t)status;
}

int64_t drift_fs_result_errno(int64_t handle) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftFsJobHead *job = drift_fs_table_lookup_locked(handle);
	int err = (job != NULL) ? job->err : EINVAL;
	pthread_mutex_unlock(&drift_fs_table_mu);
	return (int64_t)err;
}

static DriftReadDirJob *drift_fs_as_read_dir(DriftFsJobHead *job) {
	return (job != NULL && job->job_kind == DRIFT_FS_JOB_READ_DIR) ? (DriftReadDirJob *)job : NULL;
}

static DriftFileOpJob *drift_fs_as_file_op(DriftFsJobHead *job) {
	return (job != NULL && job->job_kind == DRIFT_FS_JOB_FILE_OP) ? (DriftFileOpJob *)job : NULL;
}

int64_t drift_fs_result_count(int64_t handle) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftReadDirJob *job = drift_fs_as_read_dir(drift_fs_table_lookup_locked(handle));
	int64_t count = (job != NULL) ? (int64_t)job->count : 0;
	pthread_mutex_unlock(&drift_fs_table_mu);
	return count;
}

DriftString drift_fs_result_name(int64_t handle, int64_t idx) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftReadDirJob *job = drift_fs_as_read_dir(drift_fs_table_lookup_locked(handle));
	/* out-of-range/absent -> canonical empty, never the tombstone */
	DriftString s = drift_string_empty();
	if (job != NULL && idx >= 0 && (size_t)idx < job->count) {
		s = drift_string_from_utf8_bytes(job->entries[idx].name,
		                                 (drift_isize)job->entries[idx].name_len);
	}
	pthread_mutex_unlock(&drift_fs_table_mu);
	return s;
}

int64_t drift_fs_result_kind(int64_t handle, int64_t idx) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftReadDirJob *job = drift_fs_as_read_dir(drift_fs_table_lookup_locked(handle));
	int kind = DRIFT_FK_UNKNOWN;
	if (job != NULL && idx >= 0 && (size_t)idx < job->count) {
		kind = job->entries[idx].kind;
	}
	pthread_mutex_unlock(&drift_fs_table_mu);
	return (int64_t)kind;
}

int64_t drift_fs_result_value(int64_t handle) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftFileOpJob *job = drift_fs_as_file_op(drift_fs_table_lookup_locked(handle));
	int64_t value = (job != NULL) ? job->value : -1;
	pthread_mutex_unlock(&drift_fs_table_mu);
	return value;
}

int64_t drift_fs_result_class(int64_t handle) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftFileOpJob *job = drift_fs_as_file_op(drift_fs_table_lookup_locked(handle));
	int klass = (job != NULL) ? job->klass : DRIFT_FILE_CLASS_POOL;
	pthread_mutex_unlock(&drift_fs_table_mu);
	return (int64_t)klass;
}

int64_t drift_fs_result_copy_into(int64_t handle, void *dst, int64_t cap) {
	pthread_mutex_lock(&drift_fs_table_mu);
	DriftFileOpJob *job = drift_fs_as_file_op(drift_fs_table_lookup_locked(handle));
	int64_t n = 0;
	if (job != NULL && job->op == DRIFT_FOP_READ && job->head.status == DRIFT_FS_STATUS_OK && job->value > 0 && cap > 0 && dst != NULL) {
		n = job->value < cap ? job->value : cap;
		memcpy(dst, job->buf, (size_t)n);
	}
	pthread_mutex_unlock(&drift_fs_table_mu);
	return n;
}

int64_t drift_fs_result_free(int64_t handle) {
	DriftFsJobHead *job = drift_fs_table_remove(handle);
	if (job != NULL) {
		drift_blocking_job_release(&job->base);  /* drop the VT stake */
	}
	return 0;
}

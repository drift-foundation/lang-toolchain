/* LD_PRELOAD shim: high-water mark of every Drift fiber stack.
 *
 * The runtime (posix/thread_runtime.c, drift_exec_worker) maps `stack_size + page` read/write and
 * makes the lowest page the guard. The shim recognises that mapping by its exact size (262144 + page for
 * a default spawned fiber, 8 MiB + page for the root fiber that runs main)
 * and fills the usable range with 0xA5 before the fiber first runs. At munmap (or at process exit for a mapping still live) it
 * scans up from the low end; the first byte that differs is the deepest byte the fiber wrote.
 * It measures bytes written, so a reserved but untouched tail of the deepest frame is not counted.
 * glibc's own pthread stacks do not go through the PLT and are not seen.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define CHILD ((size_t)262144)
#define ROOT ((size_t)8388608)

static struct { char *lo; size_t len; } tab[65536];
static int ntab, nfib;
static size_t peak;            /* spawned fibers (256 KiB) */
static size_t root_peak;       /* the root fiber that runs main (8 MiB) */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;

static void measure(int i) {
	size_t k = 0;
	while (k < tab[i].len && (unsigned char)tab[i].lo[k] == 0xA5) k++;
	size_t used = tab[i].len - k;
	if (tab[i].len == ROOT) { if (used > root_peak) root_peak = used; }
	else { nfib++; if (used > peak) peak = used; }
	tab[i].lo = NULL;
}

/* Only the two sizes the runtime uses by default are recognised. */
void *mmap(void *a, size_t n, int prot, int flags, int fd, off_t off) {
	static void *(*real)(void *, size_t, int, int, int, off_t);
	if (!real) real = dlsym(RTLD_NEXT, "mmap");
	void *p = real(a, n, prot, flags, fd, off);
	size_t pg = (size_t)sysconf(_SC_PAGESIZE);
	if (p != MAP_FAILED && fd == -1 && prot == (PROT_READ | PROT_WRITE) && flags == (MAP_PRIVATE | MAP_ANONYMOUS) && (n == CHILD + pg || n == ROOT + pg)) {
		memset((char *)p + pg, 0xA5, n - pg);
		pthread_mutex_lock(&mu);
		int i = 0;
		while (i < ntab && tab[i].lo) i++;
		if (i < 65536) { if (i == ntab) ntab++; tab[i].lo = (char *)p + pg; tab[i].len = n - pg; }
		pthread_mutex_unlock(&mu);
	}
	return p;
}
void *mmap64(void *a, size_t n, int prot, int flags, int fd, off_t off) { return mmap(a, n, prot, flags, fd, off); }

int munmap(void *a, size_t n) {
	static int (*real)(void *, size_t);
	if (!real) real = dlsym(RTLD_NEXT, "munmap");
	size_t pg = (size_t)sysconf(_SC_PAGESIZE);
	pthread_mutex_lock(&mu);
	for (int i = 0; i < ntab; i++) if (tab[i].lo && tab[i].lo == (char *)a + pg) measure(i);
	pthread_mutex_unlock(&mu);
	return real(a, n);
}

__attribute__((destructor)) static void report(void) {
	pthread_mutex_lock(&mu);
	for (int i = 0; i < ntab; i++) if (tab[i].lo) measure(i);
	fprintf(stderr, "[stackpaint] spawned=%d spawned_peak=%zu root_peak=%zu\n", nfib, peak, root_peak);
	pthread_mutex_unlock(&mu);
}

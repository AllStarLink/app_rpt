/*
 * LD_PRELOAD shim for the app_rpt outstream test.
 *
 * It makes one chosen system call in startoutstream() fail, and records the
 * pipes and child processes that the function creates. Calls made by the rest
 * of Asterisk are passed through unchanged.
 *
 * Each Asterisk instance is controlled by files in its own configuration
 * directory:
 *   outstream_fault   name of the call to fail, or "none"
 *   outstream_events  one line for each pipe, fork and injected failure
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <execinfo.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

/* The test pads outstreamcmd so that the copy made by startoutstream() has a size in this range. */
#define STRDUP_MIN 4000
#define STRDUP_MAX 5000

/* startoutstream() calls the intercepted function through at most a few Asterisk wrappers. */
#define CALLER_DEPTH 6

extern void *__libc_malloc(size_t size);

static int (*real_pipe)(int[2]);
static int (*real_fcntl)(int, int, ...);
static pid_t (*real_fork)(void);
static int (*real_dup2)(int, int);

static char confdir[512];
/* Set from pipe() to fork(), so that only startoutstream() is affected. */
static __thread int in_startoutstream;

static void __attribute__((constructor)) shim_init(void)
{
	char cmdline[4096];
	void *frame[1];
	char *arg, *slash;
	ssize_t len;
	int fd;

	/* Look these up now. A forked child must not wait for the dynamic linker's locks. */
	real_pipe = dlsym(RTLD_NEXT, "pipe");
	real_fcntl = dlsym(RTLD_NEXT, "fcntl64");
	real_fork = dlsym(RTLD_NEXT, "fork");
	real_dup2 = dlsym(RTLD_NEXT, "dup2");

	/* The first backtrace() allocates memory. Get that done now. */
	backtrace(frame, 1);

	fd = open("/proc/self/cmdline", O_RDONLY);
	if (fd < 0) {
		return;
	}
	len = read(fd, cmdline, sizeof(cmdline) - 1);
	close(fd);
	if (len <= 0) {
		return;
	}
	cmdline[len] = '\0';
	/* Find "-C <directory>/asterisk.conf". Other programs do not have it. */
	for (arg = cmdline; arg < cmdline + len; arg += strlen(arg) + 1) {
		slash = strrchr(arg, '/');
		if (slash && !strcmp(slash, "/asterisk.conf")) {
			snprintf(confdir, sizeof(confdir), "%.*s", (int) (slash - arg), arg);
			return;
		}
	}
}

static void event(const char *name, long value)
{
	char path[600], line[128];
	struct timespec now;
	int fd, len;

	snprintf(path, sizeof(path), "%s/outstream_events", confdir);
	fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
	if (fd < 0) {
		return;
	}
	clock_gettime(CLOCK_REALTIME, &now);
	len = snprintf(line, sizeof(line), "%ld.%03ld %s %ld\n", (long) now.tv_sec, now.tv_nsec / 1000000, name, value);
	if (write(fd, line, len) != len) {
		abort();
	}
	close(fd);
}

/*! \brief Check whether the test asked for this call to fail, and record it */
static int fault(const char *name)
{
	char path[600], wanted[32];
	ssize_t len;
	int fd;

	snprintf(path, sizeof(path), "%s/outstream_fault", confdir);
	fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return 0;
	}
	len = read(fd, wanted, sizeof(wanted) - 1);
	close(fd);
	wanted[len > 0 ? len : 0] = '\0';
	if (strcmp(wanted, name)) {
		return 0;
	}
	event(name, -1);
	return 1;
}

/*! \brief Check whether app_rpt made this call, directly or through an Asterisk wrapper */
static int called_by_app_rpt(void)
{
	void *frames[CALLER_DEPTH];
	Dl_info info;
	int i, n;

	if (!confdir[0]) {
		return 0;
	}
	n = backtrace(frames, CALLER_DEPTH);
	for (i = 0; i < n; i++) {
		if (dladdr(frames[i], &info) && info.dli_fname && strstr(info.dli_fname, "/app_rpt.so")) {
			return 1;
		}
	}
	return 0;
}

void *malloc(size_t size)
{
	if (size >= STRDUP_MIN && size < STRDUP_MAX && called_by_app_rpt() && fault("strdup")) {
		errno = ENOMEM;
		return NULL;
	}
	return __libc_malloc(size);
}

int pipe(int fds[2])
{
	struct stat st;
	int res;

	/* startoutstream() is the only user of pipe() in app_rpt. */
	in_startoutstream = called_by_app_rpt();
	if (in_startoutstream && fault("pipe")) {
		in_startoutstream = 0;
		errno = EMFILE;
		return -1;
	}
	res = real_pipe(fds);
	if (in_startoutstream && !res && !fstat(fds[0], &st)) {
		event("opened", (long) st.st_ino);
	}
	return res;
}

int fcntl64(int fd, int cmd, ...)
{
	va_list ap;
	void *arg;

	va_start(ap, cmd);
	arg = va_arg(ap, void *);
	va_end(ap);
	if (in_startoutstream && cmd == F_SETFL && fault("fcntl")) {
		in_startoutstream = 0;
		errno = EINVAL;
		return -1;
	}
	return real_fcntl(fd, cmd, arg);
}

int fcntl(int fd, int cmd, ...) __attribute__((alias("fcntl64")));

pid_t fork(void)
{
	pid_t pid;

	if (!in_startoutstream) {
		return real_fork();
	}
	if (fault("fork")) {
		in_startoutstream = 0;
		errno = EAGAIN;
		return -1;
	}
	pid = real_fork();
	if (pid) {
		in_startoutstream = 0;
		event("forked", (long) pid);
	}
	return pid;
}

int dup2(int oldfd, int newfd)
{
	static const char *const names[] = { "dup2_stdin", "dup2_stdout", "dup2_stderr" };

	if (in_startoutstream && newfd >= STDIN_FILENO && newfd <= STDERR_FILENO && fault(names[newfd])) {
		errno = EBADF;
		return -1;
	}
	return real_dup2(oldfd, newfd);
}

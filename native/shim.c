/* libclaude-ios-shim: runtime shims so a macOS-built Bun executable (retargeted to iOS)
 * runs on a Dopamine-jailbroken iOS 15 device.  No SDK headers: prototypes declared here.
 *
 * Exports (the patched executable's chained-fixup imports are rebound to this dylib by
 * retarget_macho.py --ios-shims; renamed ones are marked "as"):
 *   _pthread_jit_write_protect_np / _pthread_jit_write_protect_supported_np  (absent in iOS 15 libSystem)
 *   ___clear_cache      -> sys_icache_invalidate
 *   _ubrk_clone         -> ubrk_safeClone   (libicucore on iOS 15 predates ubrk_clone)
 *   _mmap               as _nmap    : drop MAP_JIT (kernel refuses it with EINVAL) and PROT_EXEC
 *   _mach_vm_protect    as _nvprot  : no set_maximum, no execute-only
 *   _mprotect           as _nprot   : pass-through (+trace)
 *   _mach_vm_remap      as _nvremap : pass-through (+trace)
 * Set CC_SHIM_TRACE=1 to log the big mmap/protect/remap calls to stderr.
 */
typedef unsigned long size_t;
typedef long off_t;
typedef int pid_t;
typedef int int32_t;

extern void *mmap(void *, size_t, int, int, int, off_t);
extern int mprotect(void *, size_t, int);
extern int mach_vm_protect(unsigned, unsigned long, unsigned long, int, int);
extern int mach_vm_remap(unsigned, unsigned long *, unsigned long, unsigned long, int, unsigned,
                         unsigned long, int, int *, int *, int);
extern void sys_icache_invalidate(void *, size_t);
extern void *dlsym(void *, const char *);
extern pid_t getpid(void);
extern char *getenv(const char *);
extern long write(int, const void *, size_t);
extern int snprintf(char *, size_t, const char *, ...);
extern void *dlopen(const char *, int);
extern char *strstr(const char *, const char *);
extern size_t strlen(const char *);
extern void *memcpy(void *, const void *, size_t);
extern void *malloc(size_t);

#define RTLD_DEFAULT ((void *)-2)
#define MAP_JIT 0x0800
#define PROT_EXEC 4
#define EXPORT __attribute__((visibility("default"), used))

static int trace_on = -1;
static void trace(const char *fmt, unsigned long a, unsigned long b, unsigned long c, unsigned long d) {
    char buf[240];
    int n;
    if (trace_on < 0) trace_on = getenv("CC_SHIM_TRACE") != 0;
    if (!trace_on) return;
    n = snprintf(buf, sizeof buf, fmt, a, b, c, d);
    write(2, buf, (size_t)n);
}

/* ---- JIT permission switching.  macOS-built JSC only has the "fast per-thread permissions" mode:
 * the executable pool is one RWX (MAP_JIT) region and pthread_jit_write_protect_np(0/1) flips the
 * *calling thread* between writable and executable.  Here the pool is plain memory (see nmap), so the
 * flip is emulated process-wide with mprotect(RW) / mprotect(RX) on the pool.  Consequence: while one
 * thread is writing code no other thread may execute JIT code => run with useConcurrentJIT=0 (shim_init
 * defaults that) and no Wasm JIT worker threads. */
#define MAXJIT 4
static struct { unsigned long base, len; } jit[MAXJIT];
static int njit;

static int jit_state = -1;   /* -1 unknown / 0 = RW / 1 = RX; skip redundant mprotect()s */

EXPORT void pthread_jit_write_protect_np(int enabled) {
    int i;
    enabled = enabled != 0;
    if (enabled == jit_state) return;
    for (i = 0; i < njit; i++)
        mprotect((void *)jit[i].base, jit[i].len, enabled ? (1 | PROT_EXEC) : 3);
    jit_state = enabled;
}

EXPORT int pthread_jit_write_protect_supported_np(void) {
    return 1;
}

EXPORT void __clear_cache(void *start, void *end) {
    sys_icache_invalidate(start, (size_t)((char *)end - (char *)start));
}

EXPORT void *ubrk_clone(const void *bi, int32_t *status) {
    typedef void *(*safeclone_t)(const void *, void *, int32_t *, int32_t *);
    static safeclone_t fn;
    if (!fn) fn = (safeclone_t)dlsym(RTLD_DEFAULT, "ubrk_safeClone");
    if (!fn) { if (status) *status = 16 /* U_UNSUPPORTED_ERROR */; return 0; }
    return fn(bi, 0, 0, status);
}

/* The kernel (iOS 15.1.1 + Dopamine) refuses mmap(MAP_JIT) with EINVAL for every entitlement set tried;
 * a plain RWX anonymous mapping is accepted but silently loses PROT_WRITE or PROT_EXEC.  Hand JSC a
 * plain RW mapping; its separated-W^X-heap code then mprotect()s the executable view to RX
 * (allowed because we mark the process CS_DEBUGGED in shim_init). */
EXPORT void *nmap(void *addr, size_t len, int prot, int flags, int fd, off_t off) {
    void *r;
    int isjit = (flags & MAP_JIT) != 0;
    if (flags & MAP_JIT) {
        flags &= ~MAP_JIT;
        prot &= ~PROT_EXEC;
    }
    r = mmap(addr, len, prot, flags, fd, off);
    if (isjit && r != (void *)-1 && njit < MAXJIT) {
        /* JSC puts PROT_NONE guard pages (one executable page each) at both ends of the pool: leave them. */
        unsigned long guard = 0x4000;
        jit[njit].base = (unsigned long)r + guard;
        jit[njit].len = len - 2 * guard;
        njit++;
        jit_state = 0;
    }
    if (len >= (1UL << 20)) trace("[shim] mmap len=%lx prot=%lx flags=%lx -> %lx\n", len, (unsigned long)prot, (unsigned long)flags, (unsigned long)r);
    return r;
}

/* With set_maximum=TRUE (what JSC's separated-W^X-heap setup uses) or an execute-only protection, code in
 * the mapping can no longer be executed (SIGBUS KERN_PROTECTION_FAILURE at pc).  Plain RX with the
 * maximum left alone works for a CS_DEBUGGED process. */
EXPORT int nvprot(unsigned task, unsigned long addr, unsigned long size, int set_max, int prot) {
    int p = prot, r;
    if (p == 4) p = 5;
    r = mach_vm_protect(task, addr, size, 0, p);
    if (size >= (1UL << 20)) trace("[shim] vm_protect addr=%lx size=%lx setmax=%lx prot=%lx\n", addr, size, (unsigned long)set_max, (unsigned long)prot);
    return r;
}

EXPORT int nprot(void *addr, size_t len, int prot) {
    int r = mprotect(addr, len, prot);
    if (len >= (1UL << 20)) trace("[shim] mprotect addr=%lx len=%lx prot=%lx -> %lx\n", (unsigned long)addr, len, (unsigned long)prot, (unsigned long)r);
    return r;
}

EXPORT int nvremap(unsigned t, unsigned long *a, unsigned long s, unsigned long m, int f, unsigned st,
                   unsigned long sa, int c, int *cp, int *mp, int i) {
    int r = mach_vm_remap(t, a, s, m, f, st, sa, c, cp, mp, i);
    trace("[shim] vm_remap src=%lx size=%lx -> dst=%lx r=%lx\n", sa, s, a ? *a : 0, (unsigned long)r);
    return r;
}

/* ---- dlopen: macOS framework paths -> iOS layout.  Bun's FSEvents-based recursive fs.watch dlopen()s
 * ".../CoreFoundation.framework/Versions/A/CoreFoundation" (iOS has no Versions/A) and CoreServices
 * (no FSEvents on iOS at all). */
EXPORT void *ndlopn(const char *path, int mode) {
    const char *v;
    char buf[1024];
    if (path && (v = strstr(path, ".framework/Versions/A/")) != 0) {
        size_t head = (size_t)(v - path) + 11;         /* through ".framework/" */
        const char *tail = v + 22;                      /* after "Versions/A/" */
        if (strstr(path, "/CoreServices.framework/"))
            return dlopen(0, mode);                     /* FSEventStream* below are served by this shim */
        if (head + strlen(tail) + 1 < sizeof buf) {
            memcpy(buf, path, head);
            memcpy(buf + head, tail, strlen(tail) + 1);
            return dlopen(buf, mode);
        }
    }
    return dlopen(path, mode);
}

/* ---- FSEvents does not exist on iOS: inert stubs, so recursive fs.watch() works but never fires. */
EXPORT void *FSEventStreamCreate(void *alloc, void *cb, void *ctx, void *paths, unsigned long long since,
                                 double latency, unsigned flags) {
    (void)alloc; (void)cb; (void)ctx; (void)paths; (void)since; (void)latency; (void)flags;
    return malloc(16);
}
EXPORT void FSEventStreamInvalidate(void *s) { (void)s; }
EXPORT void FSEventStreamRelease(void *s) { (void)s; }
EXPORT void FSEventStreamScheduleWithRunLoop(void *s, void *rl, void *mode) { (void)s; (void)rl; (void)mode; }
EXPORT int FSEventStreamStart(void *s) { (void)s; return 1; }
EXPORT void FSEventStreamStop(void *s) { (void)s; }

extern int setenv(const char *, const char *, int);

__attribute__((constructor)) static void shim_init(void) {
    /* JSC options (read by Bun from the environment at startup); a value already set by the user wins. */
    setenv("BUN_JSC_useConcurrentJIT", "0", 0);   /* all JIT compilation on the main thread (see above) */
    /* CS_DEBUGGED lets the process execute freshly written (unsigned) code pages. */
    typedef int (*dbg_t)(pid_t, _Bool);
    dbg_t f = (dbg_t)dlsym(RTLD_DEFAULT, "jbclient_platform_set_process_debugged");
    if (f) f(getpid(), 1);
}

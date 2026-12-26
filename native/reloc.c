/* iOS 17: a second executable segment in the main image makes the kernel map dyld without execute
   permission. Those segments are therefore loaded read-only (see prot.py) and replaced here, before
   main, by anonymous executable copies. That needs CS_DEBUGGED. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <dlfcn.h>
#include <sys/mman.h>
#include <libkern/OSCacheControl.h>
#include <mach-o/loader.h>
#include <mach/mach.h>
extern const struct mach_header_64 *_NSGetMachExecuteHeader(void);
extern int csops(pid_t, unsigned, void *, size_t);
static int debugged(void) { unsigned f = 0; csops(getpid(), 0, &f, sizeof f); return (f & 0x10000000) != 0; }
__attribute__((constructor(101))) static void reloc_exec(void) {
    int (*jb)(pid_t, _Bool) = (int (*)(pid_t, _Bool))dlsym(RTLD_DEFAULT, "jbclient_platform_set_process_debugged");
    if (jb) jb(getpid(), 1);
    const struct mach_header_64 *h = _NSGetMachExecuteHeader();
    const struct load_command *lc = (const void *)(h + 1);
    uintptr_t slide = 0;
    for (unsigned n = 0; n < h->ncmds; n++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *g = (const void *)lc;
        if (!strcmp(g->segname, "__TEXT")) { slide = (uintptr_t)h - g->vmaddr; continue; }
        if (g->initprot != VM_PROT_READ || !(g->maxprot & VM_PROT_EXECUTE)) continue;
        if (!debugged()) { fprintf(stderr, "claude-ios: cannot mark the process debugged (Dopamine needed)\n"); _exit(78); }
        void *at = (void *)(g->vmaddr + slide);
        size_t len = (g->vmsize + 0x3fff) & ~(size_t)0x3fff;
        void *tmp = mmap(0, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (tmp == MAP_FAILED) _exit(78);
        memcpy(tmp, at, len);
        if (mmap(at, len, PROT_READ | PROT_WRITE, MAP_FIXED | MAP_PRIVATE | MAP_ANON, -1, 0) != at) _exit(78);
        memcpy(at, tmp, len);
        munmap(tmp, len);
        if (mprotect(at, len, PROT_READ | PROT_EXEC)) _exit(78);
        sys_icache_invalidate(at, len);
    }
    /* The program checks its own header: give the in-memory copy the original protections back. */
    size_t page = 0x4000;
    kern_return_t k = vm_protect(mach_task_self(), (vm_address_t)h, page, 0, VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY);
    if (k) { fprintf(stderr, "claude-ios: header unprotect failed %d\n", k); _exit(78); }
    struct mach_header_64 *c = (void *)h;
    struct load_command *l = (void *)(c + 1);
    for (unsigned n = 0; n < c->ncmds; n++, l = (void *)((char *)l + l->cmdsize)) {
        struct segment_command_64 *g = (void *)l;
        if (l->cmd == LC_SEGMENT_64 && g->initprot == VM_PROT_READ && (g->maxprot & VM_PROT_EXECUTE)) g->initprot = g->maxprot;
    }
    c->flags |= MH_WEAK_DEFINES;
    if (mprotect((void *)h, page, PROT_READ | PROT_EXEC)) { perror("claude-ios: header protect"); _exit(78); }
    sys_icache_invalidate((void *)h, page);
}

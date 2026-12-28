/* open - a stand-in for macOS /usr/bin/open on iOS, for Claude Code.
 *
 * Claude Code (the macOS build) opens web pages, such as the sign-in page, with `open <url>`.
 * iOS has no such command, so /login could only show the link. This program hands http(s)
 * links to uiopen, which opens them in the default browser. The sign-in page then answers
 * Claude Code by itself, through the http://localhost:<port>/callback address it listens on.
 *
 * Anything that is not an http(s) link is refused, so it cannot start apps or open files.
 * It has to be a real executable: Bun cannot posix_spawn scripts here (see security.c).
 * execve must be the libSystem one, not a raw system call: Dopamine hooks it to trust uiopen.
 */
#define EXPORT __attribute__((visibility("default"), used))

extern int execve(const char *, char *const *, char *const *);
extern long write(int, const void *, unsigned long);

/* Called through pointers: zig's Mach-O linker often fails on lazily bound imports. */
static int (*volatile p_execve)(const char *, char *const *, char *const *) = execve;
static long (*volatile p_write)(int, const void *, unsigned long) = write;

static int starts(const char *s, const char *prefix) {
    while (*prefix) if (*s++ != *prefix++) return 0;
    return 1;
}

EXPORT int main(int argc, char **argv, char **envp) {
    static const char msg[] = "open: only http and https links can be opened on this device\n";
    int i;
    for (i = 1; i < argc; i++) {
        if (starts(argv[i], "https://") || starts(argv[i], "http://")) {
            char *args[4];
            args[0] = "uiopen"; args[1] = "--url"; args[2] = argv[i]; args[3] = 0;
            p_execve("/var/jb/usr/bin/uiopen", args, envp);
            return 127;
        }
    }
    p_write(2, msg, sizeof msg - 1);
    return 1;
}

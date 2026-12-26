/* security - a stand-in for macOS /usr/bin/security on iOS, for Claude Code.
 * Part of "Claude Code Installer (unofficial)". Not affiliated with Anthropic.
 *
 * Claude Code (the macOS build, adapted for iOS) thinks it runs on a Mac and saves your login
 * with the `security` command (macOS Keychain). iOS has no such command. A command that cannot
 * be started is a "transient" fault to Claude Code, so it then does NOT fall back to its own
 * plaintext credentials file and /login ends with "Couldn't save your login".
 *
 * This program answers like a keychain that exists but cannot be written:
 *   find-generic-password, delete-generic-password -> exit 44 (item not found)
 *   add-generic-password                          -> exit 1 (definite refusal)
 *   show-keychain-info, unlock-keychain, ...      -> exit 0
 * Claude Code then keeps the login in ~/.claude/.credentials.json (mode 0600), which it can
 * read back synchronously. (Storing the items here would not help: Claude Code reads the
 * keychain synchronously through `/bin/sh -c`, and rootless iOS has no /bin/sh.)
 *
 * `security -i` reads one command per line from stdin (Claude Code writes its updates that
 * way); the exit status is the one of the last command, like the real tool.
 *
 * It has to be a real executable: the Bun runtime inside Claude Code cannot posix_spawn
 * scripts on this system (EPERM), only Mach-O files. Built like the shim, see shim/build.sh.
 * No SDK headers, no libc: system calls are made directly.
 */
typedef unsigned long size_t;
typedef long ssize_t;

#define EXPORT __attribute__((visibility("default"), used))

/* Raw arm64 Darwin system calls: the program imports nothing from libSystem, which also keeps
 * the (flaky) zig Mach-O linker away from lazy-binding stubs. On error Darwin sets the carry flag
 * and returns the errno in x0. */
static long sys3(long n, long a, long b, long c) {
    register long x16 __asm__("x16") = n;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    unsigned long cf;
    __asm__ volatile("svc #0x80\n\tcset %[cf], cs" : "+r"(x0), "+r"(x1), "+r"(x2), [cf] "=&r"(cf) : "r"(x16) : "memory", "cc");
    return cf ? -x0 : x0;
}
static ssize_t read(int fd, void *buf, size_t n) { return sys3(3, fd, (long)buf, (long)n); }
static ssize_t write(int fd, const void *buf, size_t n) { return sys3(4, fd, (long)buf, (long)n); }
static size_t strlen(const char *s) { size_t n = 0; while (s[n]) n++; return n; }

static void put(int fd, const char *s) { write(fd, s, strlen(s)); }

static int starts(const char *s, const char *prefix, size_t n) {
    /* s[0..n) is the command word; true when it equals prefix */
    size_t i;
    for (i = 0; i < n; i++)
        if (prefix[i] == 0 || prefix[i] != s[i]) return 0;
    return prefix[n] == 0;
}

static int run(const char *w, size_t n) {
    if (starts(w, "add-generic-password", n)) {
        put(2, "security: this device has no keychain (iOS); Claude Code keeps the login in ~/.claude/.credentials.json instead\n");
        return 1;
    }
    if (starts(w, "find-generic-password", n) || starts(w, "delete-generic-password", n)) {
        put(2, "security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain.\n");
        return 44;
    }
    if (starts(w, "show-keychain-info", n) || starts(w, "unlock-keychain", n) || starts(w, "lock-keychain", n) ||
        starts(w, "set-keychain-settings", n) || starts(w, "set-keychain-password", n))
        return 0;
    if (starts(w, "default-keychain", n) || starts(w, "login-keychain", n) || starts(w, "list-keychains", n)) {
        put(1, "    \"/var/jb/var/mobile/.claude/login.keychain-db\"\n");
        return 0;
    }
    put(2, "security: unknown command\n");
    return 1;
}

static int word_end(const char *s, size_t len) {
    size_t i = 0;
    while (i < len && s[i] != ' ' && s[i] != '\t' && s[i] != '\r' && s[i] != '\n') i++;
    return (int)i;
}

/* interactive mode: one command per line on stdin; returns the status of the last command */
static int interactive(void) {
    static char buf[1 << 16];
    size_t have = 0;
    int status = 0, eof = 0;
    while (!eof) {
        ssize_t r;
        size_t start = 0, i;
        if (have == sizeof buf) have = 0; /* absurdly long line: drop it */
        r = read(0, buf + have, sizeof buf - have);
        if (r <= 0) {
            eof = 1;
            if (have == 0) break;
            buf[have++] = '\n';           /* last line without a newline */
        } else {
            have += (size_t)r;
        }
        for (i = 0; i < have; i++) {
            if (buf[i] == '\n') {
                const char *line = buf + start;
                size_t len = i - start, k = 0;
                while (k < len && (line[k] == ' ' || line[k] == '\t' || line[k] == '\r')) k++;
                if (k < len && line[k] != '#') {
                    size_t n = (size_t)word_end(line + k, len - k);
                    if (starts(line + k, "quit", n) || starts(line + k, "exit", n)) return status;
                    status = run(line + k, n);
                }
                start = i + 1;
            }
        }
        if (start > 0) {                  /* keep the unfinished tail */
            size_t j;
            for (j = 0; j < have - start; j++) buf[j] = buf[start + j];
            have -= start;
        }
    }
    return status;
}

static int same(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

EXPORT int main(int argc, char **argv) {
    int i = 1, inter = 0;
    while (i < argc && argv[i][0] == '-') {
        if (same(argv[i], "-i")) inter = 1;
        else if (same(argv[i], "-p") && i + 1 < argc) i++;
        else if (!same(argv[i], "-v") && !same(argv[i], "-q")) break;
        i++;
    }
    if (inter) return interactive();
    if (i >= argc) {
        put(2, "usage: security [-i] <command> [<args>]\n"
               "This is the iOS stand-in shipped with Claude Code Installer (no keychain on this device).\n");
        return 2;
    }
    if (same(argv[i], "help") || same(argv[i], "-h") || same(argv[i], "--help")) {
        put(2, "usage: security [-i] <command> [<args>]\n");
        return 0;
    }
    return run(argv[i], strlen(argv[i]));
}

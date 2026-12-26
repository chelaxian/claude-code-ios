# Usage: prot.py FILE : adapt a thin arm64 Claude Code binary for iOS 17 (see reloc.c).
# Every executable segment except __TEXT is loaded read-only (reloc.c restores execution), and
# MH_WEAK_DEFINES is cleared so that system frameworks do not bind to operator new in this image.
import sys, struct
with open(sys.argv[1], 'r+b') as f:
    head = f.read(32)
    if struct.unpack_from('<I', head)[0] != 0xfeedfacf: raise SystemExit('prot.py: not a thin 64-bit Mach-O')
    ncmds = struct.unpack_from('<I', head, 16)[0]
    f.seek(24); f.write(struct.pack('<I', struct.unpack_from('<I', head, 24)[0] & ~0x8000))
    off, done = 32, []
    for _ in range(ncmds):
        f.seek(off); cmd, size = struct.unpack('<II', f.read(8))
        if cmd == 0x19:
            name = f.read(16).rstrip(b'\0').decode()
            f.seek(off + 60); init = struct.unpack('<I', f.read(4))[0]
            if name != '__TEXT' and init & 4:
                f.seek(off + 56); f.write(struct.pack('<II', 5, 1)); done.append(name)
        off += size
    print('loaded read-only:', ' '.join(done) or 'none')

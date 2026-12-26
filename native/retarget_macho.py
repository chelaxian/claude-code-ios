#!/usr/bin/env python3
"""retarget_macho.py - retarget a macOS arm64 Mach-O executable to iOS.

Pure standard library (works on Python 3.8+, incl. Procursus python3.9 on a
rootless jailbreak).  Only the first few KB of the file (plus the chained-fixups
blob in __LINKEDIT) are touched; the file is never read fully into memory.

What it does (all optional steps are flags):
  * LC_BUILD_VERSION: platform 1 (macOS) -> 2 (iOS), minos/sdk rewritten.
    LC_VERSION_MIN_MACOSX is converted in place to LC_VERSION_MIN_IPHONEOS.
    If neither exists a LC_BUILD_VERSION is inserted (needs header slack).
  * LC_CODE_SIGNATURE: removed by default (--keep-signature to leave it for ldid).
    The signature blob must be the tail of __LINKEDIT/file; the file is truncated
    and __LINKEDIT filesize/vmsize fixed up.  `ldid -S<ents> file` then adds a
    fresh LC_CODE_SIGNATURE (needs 16 free bytes after the load commands).
  * --weak SYM / --weak-lib SUBSTR : set the weak_import bit of chained-fixups
    imports, so dyld binds a missing symbol to NULL instead of refusing to launch.
  * --alias OLD=NEW : rename an import (new name must be <= old name length), e.g.
    to bind a symbol missing on iOS to an existing harmless one.
  * --jitless-shims : preset: alias _pthread_jit_write_protect_np and
    _pthread_jit_write_protect_supported_np (macOS-only, absent on iOS 15) to
    _sched_yield (no-op / returns 0 => "fast JIT perms unsupported").  Only
    meaningful together with JSC_useJIT=0.
  * --shim LOADPATH : append an LC_LOAD_DYLIB (e.g. @executable_path/libclaude-ios-shim.dylib)
    and --shim-sym OLD[=NEW] : rebind that chained-fixups import to the shim dylib (library
    ordinal rewritten), optionally renaming it (NEW must be <= OLD in length).
  * --ios-shims : preset = --shim @executable_path/libclaude-ios-shim.dylib plus
    --shim-sym for _pthread_jit_write_protect_np, _pthread_jit_write_protect_supported_np,
    ___clear_cache, _ubrk_clone and _mmap=_nmap (see shim/shim.c).
  * --info : print what was found, change nothing.

Fat files: the arm64 slice is patched in place (signature stripping is only
supported for thin files).

Usage:
  retarget_macho.py claude                      # patch in place
  retarget_macho.py claude -o claude-ios        # patch a copy
  retarget_macho.py claude --info
  retarget_macho.py claude --minos 15.0 --sdk 15.0 --jitless-shims
"""
import argparse
import os
import shutil
import struct
import sys

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC, FAT_MAGIC_64 = 0xCAFEBABE, 0xCAFEBABF
CPU_TYPE_ARM64 = 0x0100000C

LC_SEGMENT_64 = 0x19
LC_CODE_SIGNATURE = 0x1D
LC_VERSION_MIN_MACOSX = 0x24
LC_VERSION_MIN_IPHONEOS = 0x25
LC_DYLD_CHAINED_FIXUPS = 0x80000034
LC_BUILD_VERSION = 0x32
LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB = 0xC, 0x80000018
LC_REEXPORT_DYLIB, LC_LOAD_UPWARD_DYLIB, LC_LAZY_LOAD_DYLIB = 0x8000001F, 0x80000023, 0x20

PLATFORM_NAMES = {1: "macOS", 2: "iOS", 3: "tvOS", 4: "watchOS", 5: "bridgeOS",
                  6: "MacCatalyst", 7: "iOSSimulator"}
PAGE = 0x4000
SHIM_DEFAULT_PATH = "@executable_path/libclaude-ios-shim.dylib"
SHIM_SYMS = ["_pthread_jit_write_protect_np", "_pthread_jit_write_protect_supported_np",
             "___clear_cache", "_ubrk_clone", "_mmap=_nmap", "_mprotect=_nprot",
             "_mach_vm_protect=_nvprot", "_mach_vm_remap=_nvremap", "_dlopen=_ndlopn"]
JITLESS_ALIASES = [("_pthread_jit_write_protect_np", "_sched_yield"),
                   ("_pthread_jit_write_protect_supported_np", "_sched_yield")]


def enc_ver(s):
    parts = [int(x) for x in s.split(".")] + [0, 0]
    return (parts[0] << 16) | (parts[1] << 8) | parts[2]


def dec_ver(v):
    return "%d.%d.%d" % (v >> 16, (v >> 8) & 0xFF, v & 0xFF)


class Slice:
    def __init__(self, f, off, size):
        self.f, self.off, self.size = f, off, size
        self.hdr = self.read(0, 32)
        magic, self.cputype = struct.unpack("<II", self.hdr[:8])
        if magic != MH_MAGIC_64:
            raise SystemExit("not a little-endian 64-bit Mach-O (magic %#x)" % magic)
        self.ncmds, self.sizeofcmds = struct.unpack("<II", self.hdr[16:24])
        self.cmds_blob = bytearray(self.read(32, self.sizeofcmds))
        self.cmds = []  # (offset_in_cmds, cmd, size)
        p = 0
        for _ in range(self.ncmds):
            cmd, sz = struct.unpack_from("<II", self.cmds_blob, p)
            self.cmds.append((p, cmd, sz))
            p += sz

    def read(self, rel, n):
        self.f.seek(self.off + rel)
        return self.f.read(n)

    def write(self, rel, data):
        self.f.seek(self.off + rel)
        self.f.write(data)

    def find(self, cmd):
        return [c for c in self.cmds if c[1] == cmd]

    def first_section_offset(self):
        best = None
        for p, cmd, sz in self.find(LC_SEGMENT_64):
            nsects = struct.unpack_from("<I", self.cmds_blob, p + 64)[0]
            for i in range(nsects):
                s = p + 72 + 80 * i
                off = struct.unpack_from("<I", self.cmds_blob, s + 48)[0]
                size = struct.unpack_from("<Q", self.cmds_blob, s + 40)[0]
                if off and size and (best is None or off < best):
                    best = off
        return best

    def dylibs(self):
        out = []
        for p, cmd, sz in self.cmds:
            if cmd in (LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB,
                       LC_LOAD_UPWARD_DYLIB, LC_LAZY_LOAD_DYLIB):
                no = struct.unpack_from("<I", self.cmds_blob, p + 8)[0]
                name = bytes(self.cmds_blob[p + no:p + sz]).split(b"\0")[0].decode()
                out.append((cmd == LC_LOAD_WEAK_DYLIB, name))
        return out  # ordinal = index + 1

    def flush_cmds(self, ncmds, sizeofcmds):
        self.write(16, struct.pack("<II", ncmds, sizeofcmds))
        self.write(32, bytes(self.cmds_blob))


def open_slices(f):
    f.seek(0, 2)
    total = f.tell()
    f.seek(0)
    magic = struct.unpack(">I", f.read(4))[0]
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        n = struct.unpack(">I", f.read(4))[0]
        out = []
        for _ in range(n):
            if magic == FAT_MAGIC:
                ct, cs, off, size, al = struct.unpack(">iiIII", f.read(20))
            else:
                ct, cs, off, size, al, _r = struct.unpack(">iiQQII", f.read(32))
            out.append((ct & 0xFFFFFFFF, off, size))
        return True, [Slice(f, o, s) for ct, o, s in out if ct == CPU_TYPE_ARM64], total
    return False, [Slice(f, 0, total)], total


def chained_imports(sl):
    """Return (dataoff, hdr dict, [(index, ordinal, weak, name, name_rel_off)])"""
    cf = sl.find(LC_DYLD_CHAINED_FIXUPS)
    if not cf:
        return None
    p = cf[0][0]
    dataoff, datasize = struct.unpack_from("<II", sl.cmds_blob, p + 8)
    blob = bytearray(sl.read(dataoff, datasize))
    (ver, starts_off, imports_off, symbols_off, count, ifmt, sfmt) = struct.unpack_from("<7I", blob, 0)
    if ifmt not in (1, 2) or sfmt != 0:
        raise SystemExit("unsupported chained imports format %d/%d" % (ifmt, sfmt))
    stride = 4 if ifmt == 1 else 8
    res = []
    for i in range(count):
        w = struct.unpack_from("<I", blob, imports_off + i * stride)[0]
        ordinal = w & 0xFF
        weak = (w >> 8) & 1
        noff = w >> 9
        a = symbols_off + noff
        name = bytes(blob[a:blob.index(b"\0", a)]).decode()
        res.append((i, ordinal, weak, name, noff))
    return dict(dataoff=dataoff, datasize=datasize, imports_off=imports_off,
                symbols_off=symbols_off, stride=stride, blob=blob), res


def ordinal_to_lib(ordinal, dylibs):
    if 1 <= ordinal <= len(dylibs):
        return dylibs[ordinal - 1][1]
    return {0: "<self>", 0xFE: "<flat-lookup>", 0xFF: "<weak-lookup>", 0xFD: "<main-exe>"}.get(ordinal, "?%d" % ordinal)


def info(sl):
    print("cputype %#x  filetype %d  ncmds %d" % (sl.cputype, struct.unpack("<I", sl.hdr[12:16])[0], sl.ncmds))
    for p, cmd, sz in sl.cmds:
        if cmd == LC_BUILD_VERSION:
            plat, minos, sdk, nt = struct.unpack_from("<IIII", sl.cmds_blob, p + 8)
            print("LC_BUILD_VERSION platform=%d(%s) minos=%s sdk=%s" % (plat, PLATFORM_NAMES.get(plat, "?"), dec_ver(minos), dec_ver(sdk)))
        elif cmd == LC_VERSION_MIN_MACOSX:
            v, s = struct.unpack_from("<II", sl.cmds_blob, p + 8)
            print("LC_VERSION_MIN_MACOSX %s sdk %s" % (dec_ver(v), dec_ver(s)))
        elif cmd == LC_VERSION_MIN_IPHONEOS:
            v, s = struct.unpack_from("<II", sl.cmds_blob, p + 8)
            print("LC_VERSION_MIN_IPHONEOS %s sdk %s" % (dec_ver(v), dec_ver(s)))
        elif cmd == LC_CODE_SIGNATURE:
            o, s = struct.unpack_from("<II", sl.cmds_blob, p + 8)
            print("LC_CODE_SIGNATURE dataoff=%d datasize=%d" % (o, s))
    for i, (w, n) in enumerate(sl.dylibs()):
        print("dylib[%d]%s %s" % (i + 1, " (weak)" if w else "", n))
    fs = sl.first_section_offset()
    print("header slack: %d bytes" % ((fs or 0) - 32 - sl.sizeofcmds))
    ci = chained_imports(sl)
    if ci:
        print("chained imports: %d" % len(ci[1]))


def patch_version(sl, minos, sdk):
    changed = False
    for p, cmd, sz in sl.cmds:
        if cmd == LC_BUILD_VERSION:
            plat = struct.unpack_from("<I", sl.cmds_blob, p + 8)[0]
            struct.pack_into("<III", sl.cmds_blob, p + 8, 2, minos, sdk)
            print("LC_BUILD_VERSION: platform %d(%s) -> 2(iOS), minos -> %s, sdk -> %s"
                  % (plat, PLATFORM_NAMES.get(plat, "?"), dec_ver(minos), dec_ver(sdk)))
            changed = True
        elif cmd == LC_VERSION_MIN_MACOSX:
            struct.pack_into("<IIII", sl.cmds_blob, p, LC_VERSION_MIN_IPHONEOS, 16, minos, sdk)
            print("LC_VERSION_MIN_MACOSX -> LC_VERSION_MIN_IPHONEOS %s" % dec_ver(minos))
            changed = True
    if not changed:
        # insert a LC_BUILD_VERSION with no tools (24 bytes)
        fs = sl.first_section_offset() or 0
        if fs - 32 - sl.sizeofcmds < 24:
            raise SystemExit("no version command and no header slack to add one")
        new = struct.pack("<IIIIII", LC_BUILD_VERSION, 24, 2, minos, sdk, 0)
        sl.cmds_blob += new
        sl.cmds.append((sl.sizeofcmds, LC_BUILD_VERSION, 24))
        sl.ncmds += 1
        sl.sizeofcmds += 24
        print("inserted LC_BUILD_VERSION platform=iOS minos=%s" % dec_ver(minos))


def strip_signature(sl, is_fat):
    sig = sl.find(LC_CODE_SIGNATURE)
    if not sig:
        print("no LC_CODE_SIGNATURE (nothing to strip)")
        return
    if is_fat:
        raise SystemExit("--strip-signature not supported on fat files; use --keep-signature")
    p, cmd, sz = sig[0]
    dataoff, datasize = struct.unpack_from("<II", sl.cmds_blob, p + 8)
    le = None
    for q, c, s in sl.find(LC_SEGMENT_64):
        if bytes(sl.cmds_blob[q + 8:q + 24]).rstrip(b"\0") == b"__LINKEDIT":
            le = q
    if le is None:
        raise SystemExit("no __LINKEDIT")
    vmaddr, vmsize, fileoff, filesize = struct.unpack_from("<QQQQ", sl.cmds_blob, le + 24)
    if dataoff + datasize != fileoff + filesize or dataoff + datasize != sl.size:
        raise SystemExit("code signature is not the tail of __LINKEDIT/file; use --keep-signature")
    if dataoff < fileoff:
        raise SystemExit("odd signature offset")
    new_filesize = dataoff - fileoff
    new_vmsize = (new_filesize + PAGE - 1) // PAGE * PAGE
    struct.pack_into("<QQ", sl.cmds_blob, le + 32, new_vmsize, fileoff)
    struct.pack_into("<Q", sl.cmds_blob, le + 48, new_filesize)
    # remove the load command
    end = sl.sizeofcmds
    sl.cmds_blob[p:end - sz] = sl.cmds_blob[p + sz:end]
    sl.cmds_blob[end - sz:end] = b"\0" * sz
    sl.ncmds -= 1
    sl.sizeofcmds -= sz
    sl.cmds = []
    q = 0
    for _ in range(sl.ncmds):
        c, s = struct.unpack_from("<II", sl.cmds_blob, q)
        sl.cmds.append((q, c, s))
        q += s
    sl._truncate_to = sl.off + dataoff
    print("stripped LC_CODE_SIGNATURE (%d bytes at %d); __LINKEDIT filesize %#x vmsize %#x"
          % (datasize, dataoff, new_filesize, new_vmsize))


def add_dylib(sl, path):
    """Append an LC_LOAD_DYLIB for `path` (needs header slack); returns its ordinal."""
    for idx, (_weak, existing) in enumerate(sl.dylibs()):
        if existing == path:                      # idempotent: re-patching an already patched file
            print("LC_LOAD_DYLIB %s already present (ordinal %d)" % (path, idx + 1))
            return idx + 1
    name = path.encode() + b"\0"
    size = (24 + len(name) + 7) // 8 * 8
    fs = sl.first_section_offset() or 0
    if fs - 32 - sl.sizeofcmds < size + 16:      # +16 keeps room for ldid's LC_CODE_SIGNATURE
        raise SystemExit("not enough header slack for LC_LOAD_DYLIB")
    cmd = struct.pack("<IIIIII", LC_LOAD_DYLIB, size, 24, 2, 0x10000, 0x10000) + name
    cmd += b"\0" * (size - len(cmd))
    old_len = len(sl.cmds_blob)
    sl.cmds_blob = sl.cmds_blob[:sl.sizeofcmds] + bytearray(cmd)
    if len(sl.cmds_blob) < old_len:
        sl.cmds_blob += bytearray(old_len - len(sl.cmds_blob))   # keep zeroing any stale tail
    sl.cmds.append((sl.sizeofcmds, LC_LOAD_DYLIB, size))
    sl.ncmds += 1
    sl.sizeofcmds += size
    ordinal = len(sl.dylibs())
    print("added LC_LOAD_DYLIB %s (ordinal %d)" % (path, ordinal))
    return ordinal


def patch_imports(sl, weak_syms, weak_libs, aliases, shim_ordinal=None, shim_syms=()):
    if not (weak_syms or weak_libs or aliases or shim_syms):
        return
    ci = chained_imports(sl)
    if not ci:
        raise SystemExit("no LC_DYLD_CHAINED_FIXUPS; --weak/--alias need chained fixups")
    meta, imps = ci
    dylibs = sl.dylibs()
    blob = meta["blob"]
    todo_weak = set()
    for i, ordinal, weak, name, noff in imps:
        if name in weak_syms:
            todo_weak.add(i)
        else:
            lib = ordinal_to_lib(ordinal, dylibs)
            if any(s in lib for s in weak_libs):
                todo_weak.add(i)
    found = {n for _, _, _, n, _ in imps}
    for s in weak_syms:
        if s not in found:
            print("warning: --weak %s: not imported" % s)
    for i in todo_weak:
        o = meta["imports_off"] + i * meta["stride"]
        w = struct.unpack_from("<I", blob, o)[0] | (1 << 8)
        struct.pack_into("<I", blob, o, w)
    if todo_weak:
        print("marked %d import(s) weak" % len(todo_weak))
    # aliases: rewrite string in the symbol pool
    for old, new in aliases:
        hits = [x for x in imps if x[3] == old]
        if not hits:
            print("warning: --alias %s: not imported" % old)
            continue
        if len(new) > len(old):
            raise SystemExit("alias %s -> %s: new name longer than old" % (old, new))
        for i, ordinal, weak, name, noff in hits:
            a = meta["symbols_off"] + noff
            blob[a:a + len(old) + 1] = new.encode() + b"\0" * (len(old) - len(new) + 1)
        print("alias import %s -> %s" % (old, new))
    # rebind imports to the shim dylib (library ordinal), optionally renaming the symbol
    for spec in shim_syms:
        old, _, new = spec.partition("=")
        new = new or old
        hits = [x for x in imps if x[3] == old]
        if not hits:
            print("warning: --shim-sym %s: not imported" % old)
            continue
        if len(new) > len(old):
            raise SystemExit("shim-sym %s -> %s: new name longer than old" % (old, new))
        for i, ordinal, weak, name, noff in hits:
            o = meta["imports_off"] + i * meta["stride"]
            w = struct.unpack_from("<I", blob, o)[0]
            w = (w & ~0xFF) | shim_ordinal
            w &= ~(1 << 8)                      # the shim provides it: strong import
            struct.pack_into("<I", blob, o, w)
            if new != old:
                a = meta["symbols_off"] + noff
                blob[a:a + len(old) + 1] = new.encode() + b"\0" * (len(old) - len(new) + 1)
        print("import %s -> shim ordinal %d%s" % (old, shim_ordinal, (" as " + new) if new != old else ""))
    sl.write(meta["dataoff"], bytes(blob))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("-o", "--output", help="write patched copy here (default: patch in place)")
    ap.add_argument("--minos", default="15.0")
    ap.add_argument("--sdk", default="15.0")
    ap.add_argument("--keep-signature", action="store_true")
    ap.add_argument("--weak", action="append", default=[], metavar="SYM")
    ap.add_argument("--weak-lib", action="append", default=[], metavar="SUBSTR")
    ap.add_argument("--alias", action="append", default=[], metavar="OLD=NEW")
    ap.add_argument("--jitless-shims", action="store_true")
    ap.add_argument("--shim", metavar="LOADPATH")
    ap.add_argument("--shim-sym", action="append", default=[], metavar="OLD[=NEW]")
    ap.add_argument("--ios-shims", action="store_true")
    ap.add_argument("--info", action="store_true")
    a = ap.parse_args()

    path = a.file
    if a.info:
        with open(path, "rb") as f:
            fat, slices, _ = open_slices(f)
            for s in slices:
                info(s)
        return
    if a.output:
        shutil.copyfile(a.file, a.output)
        path = a.output
    aliases = [tuple(x.split("=", 1)) for x in a.alias]
    shim_path, shim_syms = a.shim, list(a.shim_sym)
    if a.ios_shims:
        shim_path = shim_path or SHIM_DEFAULT_PATH
        shim_syms += SHIM_SYMS
    if shim_syms and not shim_path:
        raise SystemExit("--shim-sym needs --shim LOADPATH")
    if a.jitless_shims:
        aliases += JITLESS_ALIASES
    with open(path, "r+b") as f:
        fat, slices, total = open_slices(f)
        if not slices:
            raise SystemExit("no arm64 slice found")
        for sl in slices:
            patch_version(sl, enc_ver(a.minos), enc_ver(a.sdk))
            sl._truncate_to = None
            if not a.keep_signature:
                strip_signature(sl, fat)
            ordinal = add_dylib(sl, shim_path) if shim_path else None
            patch_imports(sl, set(a.weak), a.weak_lib, aliases, ordinal, shim_syms)
            sl.flush_cmds(sl.ncmds, sl.sizeofcmds)
            if sl._truncate_to is not None:
                f.truncate(sl._truncate_to)
    print("done: %s" % path)


if __name__ == "__main__":
    main()

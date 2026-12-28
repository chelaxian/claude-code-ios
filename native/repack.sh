#!/bin/sh
# Builds the package on the device without an SDK: takes the previous .deb, keeps its compiled
# files and replaces the scripts. `open` comes prebuilt (zig + fixseg.py, see native/open.c).
# Usage: sh repack.sh <previous .deb> <prebuilt open> <output dir>
set -eu
export PATH=/var/jb/usr/bin:/var/jb/bin:$PATH
S=$(cd "$(dirname "$0")" && pwd); W=$(mktemp -d); R=$W/pkg; P=$R/var/jb
dpkg-deb -R "$1" $R
cp $S/control $S/postinst $S/prerm $S/postrm $R/DEBIAN/
cp $S/claude $P/usr/local/bin/claude; cp $S/claude-update $P/usr/bin/claude-update
cp "$2" $P/usr/libexec/claude-code-ios/bin/open
ldid -S $P/usr/libexec/claude-code-ios/bin/open
chmod 755 $R/DEBIAN/postinst $R/DEBIAN/prerm $R/DEBIAN/postrm $P/usr/local/bin/claude $P/usr/bin/claude-update $P/usr/libexec/claude-code-ios/bin/open
dpkg-deb --root-owner-group -Zxz -b $R "$3/com.ratush.claude-code-ios_$(sed -n 's/^Version: //p' $S/control)_iphoneos-arm64.deb"
rm -rf $W

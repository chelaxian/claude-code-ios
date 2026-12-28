#!/bin/sh
# Builds the package on the device. Usage: sh build.sh <ClaudeCode.app dir> <output dir>
set -eu
export PATH=/var/jb/usr/bin:/var/jb/bin:$PATH
S=$(cd "$(dirname "$0")" && pwd); APP=$1; OUT=$2
SDK=/var/jb/usr/share/SDKs/iPhoneOS.sdk
W=$(mktemp -d); R=$W/pkg; P=$R/var/jb
mkdir -p $R/DEBIAN $P/usr/local/bin $P/usr/bin $P/usr/share/claude-code-ios $P/usr/libexec/claude-code-ios/bin $P/usr/share/doc/com.ratush.claude-code-ios $P/Applications "$OUT"
CC="clang -isysroot $SDK -arch arm64 -miphoneos-version-min=15.0 -O2 -w"
$CC -dynamiclib -install_name @executable_path/libclaude-ios-shim.dylib -undefined dynamic_lookup -o $P/usr/share/claude-code-ios/libclaude-ios-shim.dylib $S/shim.c $S/reloc.c
$CC -o $P/usr/libexec/claude-code-ios/bin/security $S/security.c
$CC -o $P/usr/libexec/claude-code-ios/bin/open $S/open.c
ldid -S $P/usr/libexec/claude-code-ios/bin/open
ldid -S $P/usr/share/claude-code-ios/libclaude-ios-shim.dylib
ldid -S $P/usr/libexec/claude-code-ios/bin/security
cp $S/retarget_macho.py $S/prot.py $S/entitlements.plist $P/usr/share/claude-code-ios/
cp $S/claude $P/usr/local/bin/claude; cp $S/claude-update $P/usr/bin/claude-update
cp $S/LICENSE.adapter $P/usr/share/doc/com.ratush.claude-code-ios/copyright
cp -R "$APP" $P/Applications/ClaudeCode.app
cp $S/control $S/postinst $S/prerm $S/postrm $R/DEBIAN/
chmod 755 $R/DEBIAN/postinst $R/DEBIAN/prerm $R/DEBIAN/postrm $P/usr/local/bin/claude $P/usr/bin/claude-update $P/usr/libexec/claude-code-ios/bin/security $P/usr/libexec/claude-code-ios/bin/open
dpkg-deb --root-owner-group -Zxz -b $R "$OUT/com.ratush.claude-code-ios_$(sed -n "s/^Version: //p" $S/control)_iphoneos-arm64.deb"
rm -rf $W

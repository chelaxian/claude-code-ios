# claude-code-ios

Claude Code CLI on rootless iOS. The package is built in two variants:

- `iphoneos-arm64` — Dopamine rootless;
- `iphoneos-arm64e` — RootHide.

Because iOS cannot run Claude Code’s native builds, this package runs the last
JavaScript release (`2.1.112`) on the bundled iOS Node runtime with V8 JIT
disabled. `2.1.113` and later are native-only and do not run on iOS.

It repacks CyPwn’s original "Claude Code" tweak, updates Claude Code, patches
ripgrep/Grep for iOS, restores colours, and opens the home-screen app in
[iGhostVT](https://github.com/owngoal-dev/iGhostVT).

## Install

Install the matching architecture package through Sileo or Zebra. It replaces
`xyz.cypwn.claude-code` and requires `wiki.qaq.ighostvt` version 1.7.0 or later (with `com.icli.icli`).
Both packages are available from [ios.ratu.sh](https://ios.ratu.sh/).

```sh
claude-auth   # API key or Max/Pro OAuth
claude
```

Tapping the Claude Code icon runs one fixed command, the package's `claude`
wrapper, in a new iGhostVT session (`ighostvt-cli new`) and opens that session
with `ighostvt://session/<id>`. No URL can make the app run anything else. Each
tap starts a new session. The RootHide build has not been run on a device.

## Build

A macOS host with Xcode’s iPhoneOS SDK is required for the launcher:

```sh
./build-launcher.sh arm64
./build.sh path/to/xyz.cypwn.claude-code_2.1.45-1_iphoneos-arm64.deb arm64
```

Use `arm64e` for the RootHide variant. The GitHub Actions workflow builds both
architectures. Packaging needs `dpkg-deb`, `python3`, `curl`, and `ldid` to
pre-sign ripgrep.

## Layout

- `bin/` — `claude` / `claude-auth` wrappers that run `cli.js` on Node with JIT off
- `lib/segmenter-shim.js` — `Intl.Segmenter` polyfill for iOS
- `lib/entitlements.xml` — JIT + disable-library-validation entitlements for node/rg
- `src/launcher.m` — home-screen app: starts the iGhostVT session
- `pkg/` — Debian control files, post-installation, and Mach-O platform patch

## Manual upgrade

Don't run `claude install`: it downloads a native binary that iOS cannot execute.
Install package upgrades instead so the launcher, Node runtime, ripgrep signature,
and iGhostVT integration remain compatible.

## Credit

The iOS packaging and Node runtime originate from CyPwn’s "Claude Code" tweak
(`repo.cypwn.xyz`, by Bryan). This project repacks it for Claude Code 2.1.112,
fixes ripgrep and colours, and adds the iGhostVT launcher.

## Native build (iOS 17, Dopamine)

`native/` holds the package for current Claude Code versions (2.1.358 and later package
revisions). Tapping the icon installs Claude Code if it is missing, checks for an update once
a day and then starts it. Signing in opens the default browser through a small `open`
stand-in (`native/open.c`), and the browser returns the result to Claude Code by itself.
`native/repack.sh` rebuilds the package from the previous one when no iOS SDK is at hand.

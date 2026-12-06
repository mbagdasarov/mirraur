# Corner cases covered

mirraur ran with every `*.archlinux.org` host blocked, and was compared against
**yay 13.1.0** and **pamac 11.7.4** with normal AUR access, on 2026-11-06
(Manjaro, pacman 7.1). How to rerun is at the bottom.

**Summary:**

| Test | Result |
|---|---|
| Upgrade detection vs yay | 311 of 311 updates identical (name, installed version, new version) |
| Upgrade detection vs pamac (incl. `--devel`) | 307 identical; the other 7 were newer on the mirror than in the AUR web API that pamac reads |
| Build + install vs yay | All 7 packages identical: version, `.PKGINFO`, file list, source commit, final install reason; same with the pamac and the pacman backend |
| pamac backend | With pamac installed, no pacman command ran as root: `pamac upgrade --no-aur`, `pamac install --no-upgrade [--as-deps]` |
| Network isolation | mirraur made 0 attempts to reach archlinux.org in any run |
| Bugs found | 6, all fixed |

## Test setup

- **Network jail** (`tests/netjail.py`): mirraur runs in its own empty
  network namespace. The only way out is a proxy that refuses
  `archlinux.org` and all its subdomains, and logs every host contacted.
  - Checked:
    - the AUR through the proxy is refused (403);
    - direct connections fail, including to the AUR's raw IP;
    - other subdomains, such as `wiki.archlinux.org`, are refused;
    - GitHub and the Manjaro repo mirror are reachable.
  - yay and pamac ran in the same kind of sandbox, with nothing blocked.
- **Fake installed packages:** all tools saw a copy of the real pacman
  database, with chosen packages set to the **previous version from their real
  git history**, not invented version numbers.
- **Nothing installed:** `tests/fake-sudo` and `tests/fake-pamac` record the
  commands that would change the system, instead of running them
  (fake-pamac passes read-only commands to the real pamac). makepkg ran with
  `--nodeps`.
- **Separate gpg keyrings** per tool; the user's `~/.gnupg` is not touched.

## 1. Version detection (`versions` test)

The 300 most popular AUR package bases not in the official repos, plus the 44
AUR packages installed on the test machine; 274 bases had an older version in
their history. Plus 3 `-git`
packages (`gtk-nocsd-git`, `cmd-polkit-git`, `maclean-git`) installed at the
version their PKGBUILD states, which only an upstream check can see past.
Compared: `yay -Qua`, `pamac checkupdates -a [--devel]`,
`mirraur checkupdates [--devel]`.

| Corner case | Example from the run | Result |
|---|---|---|
| Epoch (`1:` prefix) | `brave-bin 1:1.98.63-1 -> 1:1.99.55-1`, 16 in total | identical in all three |
| Epoch + VCS package | `umbriel-git 1:0.1.0.r1225…` | identical |
| VCS packages, PKGBUILD version | 12, e.g. `auracle-git r426… -> r427…` | identical to yay |
| VCS packages with `--devel` (real upstream version from `pkgver()`) | 14, e.g. `auracle-git -> r468.7813971-1`, `gtk-nocsd-git r313 -> r360` | identical to pamac. **Bug found, fixed**: mirraur skipped the upstream check when the PKGBUILD version was newer too |
| Split packages (name ≠ pkgbase) | 42, e.g. `clion-jre`, `xlibre-xserver-xvfb`, `wps-office-mime-cn` | identical |
| Only pkgrel bumped | `android-sdk 26.1.1-1 -> 26.1.1-2` | identical |
| Pre-release version strings | `0.2.2alpha.3 -> 0.2.2rc.1`, `3.0.0_beta_2 -> 3.0.0_beta_3` | identical |
| pkgrel `0` | `via-bin 2.2.0-0 -> 3.0.0-0` | identical |
| One half of a split package outdated, other half current | `libsoup` current, `libsoup-docs` outdated | **bug found, fixed**: mirraur also reinstalled the current half. Now only the outdated part, like yay |
| Installed foreign package not on the AUR | packages on the test machine that no repo or AUR branch has | all skip it; mirraur warns |
| Installed AUR packages, all current | 44 bases | nothing reported |
| Mirror vs AUR freshness | `tutanota-desktop-bin`, `dux-*`, `vesktop`, `visual-studio-code-bin` | mirraur showed **newer** versions than yay and pamac. The AUR's own git server had the same commit as the mirror; only the AUR web API that yay and pamac read was behind |
| Mirror is a faithful copy | pamac's clones in `/var/tmp/pamac-build-*`, yay's clones in the build test | commit hashes identical to the real AUR |
| Output format | `checkupdates` and `checkupdates -q` | same layout and exit code (100 = updates) as pamac |

## 2. Build and install (`build` test)

yay and mirraur really built these. The package files were compared
(`.PKGINFO` minus build date, plus the full file list), along with the
recorded commands.

| Corner case | Package | Result |
|---|---|---|
| Ordinary single package | `jmtpfs` 0.5-2 → 0.5-3 | identical |
| VCS package whose `pkgver()` goes past the PKGBUILD version | `gtk-nocsd-git`: PKGBUILD says r313, both built **r360.5e933b8-1** | identical |
| Package installed *as a dependency* | `gtk-nocsd-git` | stays a dependency in both |
| Split package, only one half installed | `ttf-merriweather-sans` (`-variable` not installed) | identical; neither installs the other half |
| Update adds a new AUR-only dependency | `lib32-libpcap` → needs `lib32-libnl` | both build `lib32-libnl` first and mark it `--asdeps`; package identical |
| Update adds a dependency on a sibling from the same PKGBUILD | `mullvad-vpn-bin` → needs `mullvad-vpn-daemon-bin` | **bug found, fixed**: was looked up as its own branch and failed. Now both go into one pacman transaction and the sibling is marked `--asdeps`; both identical |
| Fresh install (`mirraur install`, then named `build`) | `localsend-bin` | identical; explicit in both |
| Sources signed with PGP (`validpgpkeys`) | `lib32-libnl`, `mullvad-vpn-bin` | **feature added**: offers to import missing keys, like yay |
| PKGBUILD sets root ownership in `package()` | `mullvad-vpn-bin`, `localsend-bin` | identical (needed the full-ID sandbox, see section 4) |
| Upstream source server broken | `lib32-libcanberra` (`git.0pointer.net` serves a certificate for the wrong name, for everyone) | both fail. yay aborts the whole run; mirraur skips that package and continues |
| Dependent of a dependency that isn't really installed | `lib32-libpcap` | both fail to link; a test limitation, since installs are only recorded |
| `upgrade` = whole system | repos, then AUR | runs `pacman -Syu` first, then builds AUR packages, like pamac |
| `--keep` / `KeepBuiltPkgs` | all | built packages copied into pacman's cache, like pamac |

### Install reasons

All end with the same reasons; they just get there differently:

| Package | yay | mirraur, pamac backend | mirraur, pacman backend | Final reason |
|---|---|---|---|---|
| upgraded, was explicit | `-U`, then `-D --asexplicit` | `pamac install` (keeps the reason) | `-U` (keeps the reason) | explicit |
| upgraded, was a dependency (`gtk-nocsd-git`) | `-U`, then `-D --asdeps` | `pamac install` (keeps the reason) | `-U` (keeps the reason) | dependency |
| new AUR dependency (`lib32-libnl`) | `-U`, then `-D --asdeps` | `pamac install --as-deps` | `-U`, then `-D --asdeps` | dependency |
| new sibling dependency (`mullvad-vpn-daemon-bin`) | `-U`, then `-D --asdeps` | `pamac install --as-deps` daemon, then `pamac install` main package | one `-U` for both, then `-D --asdeps` | dependency |
| fresh install (`localsend-bin`) | `-U`, then `-D --asexplicit` | `pamac install` | `-U` | explicit |

The "keeps the reason" entries are how libalpm, which pacman and pamac both
use, treats upgrades unless told otherwise. With the recording stand-ins this
was checked by command, not by a real transaction (see Limitations).

## 3. pamac-compatible commands (checked on a real system, read-only)

`build` was later merged into `install` (repos first, then the AUR); the
`build` rows below ran under the old name. `install --dry-run` was rechecked
with repo, AUR, mixed, group, provides, split-package and missing names, on
the pamac and the pacman backend.

| Command | Checked |
|---|---|
| `checkupdates`, `-q` | pamac's table / one-line format; exit codes 100 / 0 |
| `upgrade --dry-run` | lists repo updates and the `pacman -Syu` it would run, then the AUR plan |
| `build --dry-run pamac-aur` | finds AUR dependency `libpamac-aur`, builds it first, `--asdeps` |
| `build --no-clone` | uses local files for the package **and** its AUR dependencies (fixed: dependencies came from the mirror at first) |
| `build` with no names | builds the PKGBUILD in the current directory |
| `clone -r` | exports build files of the package and its AUR dependencies |
| `info` | repo packages via pacman, AUR packages from the mirror (incl. installed version, commit date) |
| `search` | repo search via pamac; AUR via the local index: package base names without setup, names and descriptions after `--update-index` |
| `list`, `install`, … | passed to pamac unchanged |

## 4. Dependencies that can't be found by name

The mirror only has one branch per pkgbase. Measured on the full AUR
(123,979 packages) against the official repos:

| Kind of AUR-only dependency | Packages | mirraur |
|---|---|---|
| Is itself a pkgbase | most | resolved |
| Sibling split package from the **same** PKGBUILD | 1,365 | resolved |
| Split package of a **different** pkgbase, e.g. `pidgin` → `libpurple` | 937 | not resolved; names the missing dependency |
| Only a `provides`, e.g. `displaylink` → `evdi` | 2,446 | not resolved; names the missing dependency |

The last two rows add up to 3,337 packages (2.7% of the AUR). They only
matter when that dependency isn't installed yet.

## 5. Bugs found by testing, all fixed

1. A new dependency on a split sibling was looked up as its own branch, so
   the upgrade failed.
2. Split packages were installed in separate pacman calls. Siblings that
   depend on each other must go into one transaction.
3. Building `X` installed every split package of its base. Now only `X`.
4. When only part of a split package was outdated, the current parts were
   reinstalled too.
5. Missing PGP keys weren't offered for import.
6. `--devel` skipped the upstream check when the PKGBUILD version was newer
   too, so it reported an older version than pamac.

Also from testing: `build --no-clone` took AUR dependencies from the mirror
instead of the local build directory. Fixed.

Test-environment fixes: with bubblewrap only the user's own ID exists, so
fakeroot's `chown` to root failed for both tools. `netjail.py` now uses
`unshare` with the user's subordinate IDs. Also, gpg's helper daemon started inside
a jail kept running without network and was reused later; the harness now
restarts it.

## Limitations

What mirraur can't do, as of now:

1. **The mirror is only branches named by pkgbase.**
   - `search` matches package base names until the full index is built with
     `mirraur search --update-index`; then names and descriptions, and `info`
     finds split packages. No votes or popularity to rank results by.
   - The mirror has about 174,000 branches, more than the AUR has packages, so
     it seems to keep deleted packages; they show up in search results.
   - A *new* dependency that is a split package of another PKGBUILD, or only a
     `provides`, can't be resolved when building (2.7% of packages). mirraur
     names it, and you run `mirraur install <pkgbase>` first.
2. **Only PKGBUILDs come from the mirror.** Sources still download from their
   upstream URLs. If those are blocked or broken, the build fails, as it would
   with yay or pamac.
3. **No AUR web data:** votes, popularity, out-of-date flags, maintainer,
   comments, or notices about deleted or merged packages.
4. **Trust:** the mirror is one more place where a PKGBUILD could be changed.
   Use `d` at the prompt to review diffs. `--devel` runs each `-git`
   PKGBUILD's `pkgver()` before you review it (pamac does the same).
5. **Downgrades:** `--enable-downgrade` applies to repo packages only. There is
   no AUR downgrade to an older mirror commit; use `--keep` to keep built
   packages in pacman's cache.
6. **pacman with pamac installed:** only two read-only checks still use
   pacman, because pamac has no equivalent: `pacman -T` (is a dependency
   satisfied) and `pacman -Sddp` (can a repo provide it). makepkg also calls
   `pacman -T` internally. `--keep` copies built packages to pacman's cache with
   `sudo cp`, because pamac has no command for that.
7. **pamac backend details:**
   - pamac can't change an install reason afterwards, so new dependencies are
     installed in their own `pamac install --as-deps` before the package that
     needs them. If a new dependency itself required the exact new version of a
     package in the second step, the first step would fail. The pacman backend
     does it in one transaction.
   - pamac transactions were only recorded in the tests: pamac asks for
     authorization through polkit, which can't run unattended.
8. **Other differences from pamac:**
   - repo actions (`reinstall`, `remove`, `list`, `clean`) need pamac installed;
   - the repo part of `checkupdates` needs pamac or `checkupdates`
     (pacman-contrib);
   - `clone` writes plain files, not a git checkout;
   - there's no "edit build files" prompt, only diff review.
9. **Not covered by tests yet:**
   - a real install on the live system (all installs were recorded only,
     with pamac and with pacman);
   - `IgnorePkg` / `IgnoreGroup` / `--ignore`;
   - `conflicts` / `replaces`;
   - the interactive prompts;
   - the `{pkgbase}` URL-template mirror layout against a real server;
   - systems without pamac (plain Arch with pacman-contrib);
   - `search` results compared with pamac's (checked by hand only).

For the first real run, start small: `mirraur upgrade --dry-run`, then
`mirraur install <one package>`.

Since then: builds moved to `/tmp/mirraur-<uid>` when `/tmp` is a tmpfs, with
each package's build directory deleted after install. Checked by hand with a
real `yay-bin` build (install recorded): built in tmpfs, directory removed
after install, kept after a failed build; a symlink planted at the path is
refused; loose permissions are reset to 0700. The harness sets
`clean_build = false`, since it compares the built files afterwards.

## Rerunning

```sh
# any yay binary works, e.g. the official release from github.com/Jguer/yay
python3 tests/compare_with_yay.py --yay ./yay --work /tmp/mt-versions versions @bases.txt \
    --devel gtk-nocsd-git --devel cmd-polkit-git --devel maclean-git
python3 tests/compare_with_yay.py --yay ./yay --work /tmp/mt-build build --backend pamac \
    --upgrade jmtpfs --upgrade ttf-merriweather-sans --upgrade gtk-nocsd-git:dep \
    --upgrade lib32-libpcap --upgrade mullvad-vpn-bin --install localsend-bin
```

`--upgrade NAME` fakes an older installed version of NAME (`BASE/NAME` if the
pkgbase differs; `:dep` installs it as a dependency). The script exits
non-zero if any result differs. Each tool's full output and the hosts it
contacted are saved in the work directory.

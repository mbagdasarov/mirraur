# mirraur: developer notes

Internal documentation: how mirraur is built, the rules a change has to keep,
and how to test it. User documentation is in the [README](../README.md).

## Repository layout

| Path | What |
|---|---|
| `mirraur` | The whole program: one executable Python file, standard library only |
| `tests/netjail.py` | Runs a command with no network except through a filtering, logging proxy |
| `tests/fake-sudo`, `tests/fake-pamac` | Stand-ins that record system-changing commands instead of running them |
| `tests/compare_with_yay.py` | Compares mirraur with yay and pamac (`versions` and `build` tests) |
| `tests/CORNER_CASES.md` | Test results, every covered corner case, and the current limitations |

## Ground rules

These are what make mirraur safe to use next to yay and pamac. A change that
breaks one of them is a bug.

1. **One file, no dependencies.** `mirraur` must run when copied anywhere,
   with only Python's standard library, `git`, `pacman` and `makepkg`.
   Python 3.9 is the floor (`str.removeprefix`). `tomllib` (3.11+) is
   optional: without it the config file is ignored with a warning.
2. **Never alter the package.** Build the mirror's PKGBUILD as-is with plain
   `makepkg`. No `pkgrel` bumps, no version suffixes, no patched PKGBUILDs.
   yay and pamac must see an ordinary AUR package with the version they
   expect.
3. **Keep install reasons.** Upgrades must not change explicit/dependency
   reasons. New AUR dependencies are installed as dependencies.
4. **Don't touch other helpers' state.** yay's, paru's and pamac's clones are
   read for diffs and never written.
5. **pamac first.** When pamac is installed, every system change and every
   repo query it can answer goes through pamac. Only the read-only
   `pacman -T` and `pacman -Sddp` are allowed to bypass it.
6. **Never run as root.** makepkg refuses root anyway. Root comes only from
   the configured `sudo` command, for specific steps.
7. **The CLI follows pamac.** New actions and options should use pamac's names
   and semantics where pamac has an equivalent.

## How it works

`mirraur` is split into sections by `# ----` banner comments, in this order.

### Config and build directory

- `Config` is a dataclass whose fields are the TOML keys. Unknown keys warn.
  `None` means "follow the system" (`builddir`, `keep_built`, `clean_build`)
  and is resolved in `main()`.
- `CONFIG_TEMPLATE` (near the end of the file) is what `--install` writes. It
  must list every `Config` field, commented out, with its default. The short
  config listing in the README has to match it too.
- `default_builddir()` picks `/tmp/mirraur-<uid>` when `/tmp` is a tmpfs (read
  from `/proc/self/mounts`), else `~/.cache/mirraur/build`.
  `private_dir()` creates the `/tmp` one with mode 0700. It refuses a symlink
  or a directory owned by someone else, because `/tmp` is shared.

### pacman side and the `PM` backend

- Installed packages are read straight from `/var/lib/pacman/local/*/desc`
  (`local_db()`, `foreign_packages()`). Package file metadata comes from
  `.PKGINFO` via `bsdtar`. Versions are compared with the `vercmp` binary.
- `PM` holds the backend choice: pamac when installed (or
  `backend = "pamac"`), pacman otherwise.

| Job | pamac backend | pacman backend |
|---|---|---|
| repo upgrade (first step of `upgrade`) | `pamac upgrade --no-aur` | `sudo pacman -Syu` |
| install built packages | `pamac install --no-upgrade <files>`; new AUR dependencies first, with `--as-deps` | `sudo pacman -U <files>`, then `pacman -D --asdeps` |
| missing repo build dependencies | `pamac install --no-upgrade --as-deps`, before makepkg | `makepkg --syncdeps` |
| list foreign packages | `pamac list --foreign` | `pacman -Qqm` |
| repo updates / info / search | `pamac checkupdates` / `info` / `search` | `checkupdates` (pacman-contrib) / `pacman -Si` / `-Ss` |
| repo part of `install` | `pamac install` | `sudo pacman -S` (`-U` for files) |
| `reinstall`, `remove`, `list`, `clean` | `execvp` to pamac in `main()` | not available |
| `--keep` | `sudo cp` into pacman's cache (pamac has no command for it) | same |

pamac can't change an install reason after the fact. That's why the pamac
backend installs new dependencies in a separate `pamac install --as-deps`
before the packages that need them. The pacman backend does everything in one
`-U` transaction. Split siblings that depend on each other must always end up
in the same transaction.

pamac output is parsed under `LC_ALL=C` (`PM.query`).

### `.SRCINFO` parsing

`SrcInfo` parses the mirror's `.SRCINFO`, never the PKGBUILD. Per-package
overrides of `depends`, `provides` and similar keys are handled by
`get(pkg, key)`. `deps(names, nocheck)` is the union for the packages being
installed.

### Mirror

`Mirror` caches what it fetches in a local bare repo,
`~/.cache/mirraur/mirror.git`.

- **Branch layout** (default, GitHub): one `git fetch --depth=1` asks for all
  needed `refs/heads/<pkgbase>` at once. git aborts on the first missing ref,
  so that ref is parsed from stderr, dropped, and the fetch is retried.
- **Per-repo layout:** a mirror URL containing `{pkgbase}` means one repo per
  package, fetched one by one (`+HEAD:refs/heads/<pkgbase>`). Search has no
  branch list to work with in this layout (`Index.supported` is false).
- After a successful build, `refs/mirraur/built/<pkgbase>` points to the
  commit that was built. It is the "before" side of the next review diff, and
  as a ref it keeps those objects from being garbage-collected.
- Build files are exported with `git archive` into the build dir, never
  checked out.

### Search index

`Index` lives in `~/.cache/mirraur/index.json` (`"format": 1`, keyed by mirror
URL; a different URL starts a fresh index).

- `heads`: every branch → commit, from one `git ls-remote --heads`
  (about 12 MB). It is refreshed when older than `INDEX_MAX_AGE` (1 h). If the
  listing fails, the old list is used with a warning.
- `pkgs`: parsed `.SRCINFO` data (version, pkgnames, descriptions, provides)
  for packages seen so far, or for all of them after `--update-index`
  (`full = true`, then kept complete on every refresh).
- `fetch_srcinfo_batch()` downloads only `.SRCINFO` files. It works in a
  throwaway partial clone (`--filter=blob:none`): it fetches commits and trees
  by id at depth 1, finds each `.SRCINFO` blob id by parsing the raw tree
  object, then fetches just those blobs. Both steps read objects with
  `git cat-file --batch`. If one object id is unavailable (for example a
  branch force-pushed since the listing), the whole fetch fails, so
  `fetch()` bisects the id list until the bad one is isolated and skipped.
  Batches of `INDEX_BATCH` (2000) run on `INDEX_WORKERS` (4) threads.
- `base_of(pkgname)` maps split package names to their base. `install` and
  `info` use it when a name isn't a branch.

### Planning

A plan is `dict[pkgbase, Target]`. `Target.kind` is `upgrade`, `install`,
`dep` or `devel`. `names` are the pkgnames to install from that base, and
`asdeps` is the subset installed as dependencies. `needs` holds the bases
that must be built first.

- `find_upgrades()`: foreign packages grouped by `%BASE%`, minus
  IgnorePkg/IgnoreGroup/`--ignore`. Each base is fetched and compared with
  `vercmp`. For a split package, only the outdated pkgnames are planned (as
  yay does). With `--devel`, `devel_version()` runs
  `makepkg --nobuild --nodeps --skipinteg --noprepare` and
  `makepkg --printsrcinfo` to learn the version `pkgver()` gives now, and
  plans a `devel` target if that is newer than both the installed and the
  PKGBUILD version.
- `find_installs()`: names are tried as pkgbases first, then through the
  index's `base_of()`. A name that is a pkgname installs that package only. A
  bare pkgbase that isn't itself a pkgname installs all of its packages.
- `cmd_install` first asks the repos about every name with `pacman -Sddp`
  (read-only). Repo targets go to pamac/pacman and the rest to the AUR plan.
  Names found nowhere abort everything before anything is installed.
- `resolve_deps()` iterates until nothing new appears. Each dependency is
  checked in this order:
  1. provided by a package already in the plan → add a `needs` edge;
  2. satisfied (`pacman -T`) or available in a repo (`pacman -Sddp`) → skip;
  3. a split sibling of a planned base → add it to that target's `names` and
     `asdeps`;
  4. otherwise fetch a branch of that exact name. With `--no-clone`, use
     `<builddir>/<name>/PKGBUILD` if present.

  Anything left over is a fatal error. The message explains the pkgbase
  limitation.
- `build_order()` is a depth-first topological sort over `needs`, sorted for
  determinism. It raises on a cycle.

### Review

`review_text()` diffs against, in order: `refs/mirraur/built/<pkgbase>`, then
the first existing `review_dirs` entry (`{cache}`, `{user}` and `{pkgbase}`
are substituted), else it shows the full files. Output goes through `$PAGER` (default
`less -R`).

### Execution

`execute()` prints the plan, handles `--dry-run`, and asks for confirmation
(`d` = review). Then it offers to import missing `validpgpkeys` with gpg, and for
each target in order:

- skip it if something it `needs` failed (and mark it failed in turn);
- `build()`: export from the mirror, install missing repo build dependencies,
  run makepkg;
- `install()`: run the backend's install commands;
- `finish_built()`: with `--keep`, copy the packages to pacman's cache;
- `mark_built()`, then delete the build dir if `clean_build`.

A failed package doesn't stop unrelated ones. Unlike yay, mirraur keeps going
with the rest. The exit code is 1 if anything failed.

### Entry point

`main()` passes pamac-only actions straight through with `execvp`, parses
arguments (`build_parser()`, defaults from `DEFAULTS`), refuses root, checks
for `git`, `makepkg`, `pacman` and `vercmp`, resolves the config, and
dispatches to `cmd_*`. Errors meant for the user are raised as `Fatal` and
printed without a traceback.

## Conventions

- Output goes through `msg()` (`::` step), `warn()`, `error()`, and
  `ask()` for prompts. Raise `Fatal` for errors that end the run.
- External commands go through `run()`. git commands use `GIT_ENV` (C locale,
  no credential prompts).
- Validate package names with `NAME_RE` before they reach a git refspec or a
  path.
- Don't write anywhere but `~/.cache/mirraur`, the build dir, and (through
  the backend, as root) pacman's cache and the system.
- A user-visible change also goes into the README. A new or changed corner
  case goes into `tests/CORNER_CASES.md`, along with its limitations list.

## Running from the source tree

`./mirraur` runs directly; there's no build step. Use `--dry-run` freely: it
fetches from the mirror but builds and installs nothing. To try real builds
without touching the system, use the test harness below. `./mirraur --install`
copies the file to `/usr/local/bin` (or `~/.local/bin` with `--user`).

A quick syntax and import check:

```sh
python3 -m py_compile mirraur tests/*.py
```

## Tests

The tests compare mirraur, running with every `*.archlinux.org` host blocked,
against yay and pamac running with normal AUR access. Nothing on the real
system changes.

### Pieces

- **`tests/netjail.py [--deny DOMAIN]... [--no-deny] [--log FILE] [--localdb DIR] -- CMD...`**
  runs `CMD` in an empty network namespace. A forwarder inside the namespace
  exposes `127.0.0.1:3128` and tunnels it over a unix socket to a proxy
  outside, which refuses denied domains (default `archlinux.org` and
  subdomains) and logs every host contacted. `--localdb` bind-mounts a fake
  `/var/lib/pacman/local`.
  - With subordinate IDs (`/etc/subuid`, `/etc/subgid`, `newuidmap`) it uses
    `unshare` with a full ID mapping, so fakeroot can `chown` to root, which
    many PKGBUILDs need. Otherwise it falls back to `bwrap`, where only your
    own UID exists. Force either with `--backend`.
- **`tests/fake-sudo`** appends the command to `$FAKESUDO_LOG` instead of
  running it.
- **`tests/fake-pamac`** passes `list`, `info`, `search` and `checkupdates`
  to the real pamac and records everything else to `$FAKESUDO_LOG`.
- **`tests/compare_with_yay.py`** builds the fake local database (a copy of
  the real one, with chosen packages set to the previous version from their
  real git history), runs each tool in its own jail with separate gpg
  keyrings, and diffs the results. The mirraur config it writes uses the
  fakes as `sudo` and `pamac` and sets `clean_build = false`.

### Requirements

- a `yay` binary (any release, e.g. from github.com/Jguer/yay), passed with `--yay`
- `pamac` (read-only commands are run for real)
- `bubblewrap`, or `unshare` plus subordinate IDs for full fakeroot support
- disk space in the `--work` directory for clones and builds

### Running

```sh
# upgrade detection: yay -Qua vs pamac checkupdates -a vs mirraur checkupdates
python3 tests/compare_with_yay.py --yay ./yay --work /tmp/mt-versions versions @bases.txt \
    --devel gtk-nocsd-git --devel cmd-polkit-git --devel maclean-git

# real builds and recorded installs, compared file by file
python3 tests/compare_with_yay.py --yay ./yay --work /tmp/mt-build build --backend pamac \
    --upgrade jmtpfs --upgrade ttf-merriweather-sans --upgrade gtk-nocsd-git:dep \
    --upgrade lib32-libpcap --upgrade mullvad-vpn-bin --install localsend-bin
```

- `versions` takes pkgbases, or `@file` with one per line. `--devel PKGBASE`
  installs a VCS package at its PKGBUILD version and compares
  `pamac checkupdates -a --devel` with `mirraur checkupdates --devel`.
- `build`: `--upgrade NAME` fakes an older installed version (`BASE/NAME` if
  the pkgbase differs; `:dep` marks it as a dependency). `--install NAME` is a
  fresh install. `--backend pamac|pacman` picks what mirraur installs with.
  makepkg runs with `--nodeps` for both tools.
- The script exits non-zero if any result differs. Each tool's full output,
  recorded commands and contacted hosts are saved in the work directory.

### Not covered yet

A real install on a live system; `IgnorePkg`/`IgnoreGroup`/`--ignore`;
`conflicts`/`replaces`; interactive prompts; the `{pkgbase}` mirror layout
against a real server; systems without pamac; search results compared with
pamac's. The current list is in
[tests/CORNER_CASES.md](../tests/CORNER_CASES.md#limitations). For anything
on that list, test by hand with `--dry-run` first.

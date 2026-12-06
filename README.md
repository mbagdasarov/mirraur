# mirraur

**Keep updating your AUR packages when `aur.archlinux.org` is down or blocked.**

mirraur is an AUR helper that fetches PKGBUILDs from a **git mirror of the AUR**
instead of the AUR itself. Its commands work like pamac's. The packages it
builds are the same ones yay and pamac would build, so once the AUR is
reachable again your usual helper picks up where mirraur left off.

[![License: GPL v3](https://img.shields.io/badge/license-GPLv3-blue.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)
![Arch Linux / Manjaro](https://img.shields.io/badge/platform-Arch%20%7C%20Manjaro-1793d1.svg)

```console
$ mirraur checkupdates
$ mirraur upgrade
$ mirraur install some-aur-package
```

## Why

The AUR is a single website. When it is unreachable (an outage, an attack, a
network that blocks it), AUR helpers can't check for updates or fetch
PKGBUILDs, so AUR packages go stale and security fixes wait.

Arch Linux publishes an official mirror of every AUR package on GitHub,
[github.com/archlinux/aur](https://github.com/archlinux/aur): one branch per
package base, with the same commit hashes as the real AUR repositories.
mirraur uses that mirror (or any other one you point it at) for everything the
AUR normally provides.

## Features

- **pamac-compatible commands:** `checkupdates`, `upgrade`, `install`,
  `clone`, `info`, `search`, with the same options. Repo actions (`remove`,
  `list`, …) are passed to pamac.
- **The same packages as yay and pamac:** identical PKGBUILDs, versions, and
  install reasons, built with plain `makepkg` and your `makepkg.conf`. This was
  checked against yay and pamac on more than 300 packages; see
  [the test report](tests/CORNER_CASES.md).
- **Works with or without pamac:** with pamac installed, every system change
  goes through it. Without pamac, mirraur uses pacman and `sudo`, `doas` or
  `run0`.
- **Mixed installs:** `mirraur install` takes repo packages and AUR packages
  in one command, and builds the AUR dependencies they need.
- **PKGBUILD review:** press `d` at the prompt to see what changed since your
  last build, or since yay's, paru's or pamac's clone.
- **`-git` packages:** `--devel` checks upstream for new commits, like pamac.
- **Search** of package names out of the box, and of names and descriptions
  after a one-time index download.
- **Builds in RAM** when `/tmp` is a tmpfs, and cleans up after itself.
- **A single Python file** with no dependencies beyond what Arch already has.

## Requirements

- Arch Linux or an Arch-based distribution (Manjaro, EndeavourOS, …)
- `pacman`, `makepkg` and `git`
- Python 3.9 or newer (3.11+ to read the config file)
- Optional: `pamac`; `pacman-contrib` for repo updates in `checkupdates`
  when pamac isn't installed

## Installation

```sh
git clone https://github.com/mbagdasarov/mirraur.git
cd mirraur
./mirraur --install          # to /usr/local/bin, with sudo
./mirraur --install --user   # to ~/.local/bin, no root needed
```

To update, pull and run `--install` again. To remove: `mirraur --uninstall [--user]`.

## Usage

```sh
mirraur checkupdates [-a|--no-aur] [-q] [--devel] [--builddir DIR]
    # repo + AUR updates in pamac's format; exit code 100 if there are any

mirraur upgrade|update [--dry-run|-d] [--no-confirm] [--ignore a,b] [--devel]
                       [--force-refresh|--no-refresh] [--enable-downgrade]
                       [--download-only|-w] [--overwrite GLOB] [-a|--no-aur] [--builddir DIR]
    # the whole system: repo packages first, then AUR packages from the mirror

mirraur install [--dry-run|-d] [--no-confirm] [--as-deps|--as-explicit]
                [--upgrade|--no-upgrade] [--ignore a,b] [--overwrite GLOB]
                [--download-only|-w] [--keep|-k|--no-keep] [--no-clone]
                [--builddir DIR] [package...]
    # repo packages through pamac (or pacman), the rest built from the mirror;
    # no package names = build the PKGBUILD in the current directory

mirraur clone [--recurse|-r] [--overwrite] [--quiet|-q] [--builddir DIR] package...
mirraur info [-a|--no-aur] package...
mirraur search [-a|--no-aur] [-q] [--update-index] term...

mirraur reinstall|remove|list|clean ...   # passed to pamac as-is
```

`--config FILE` and `--mirror URL` work with every action.

**First time?** Start with a dry run to see what would happen:

```sh
mirraur upgrade --dry-run
```

### Search

The mirror has no search API, so mirraur keeps a local index. Out of the box,
`search` matches package names (one quick listing of the mirror, cached for an
hour). For names *and* descriptions, like pamac, build the full index once:

```sh
mirraur search --update-index   # ~140 MB download, ~50 MB on disk
```

Later refreshes only fetch packages that changed. The full index also lets
`info` and `install` find split packages (such as `libpurple`, built by
`pidgin`) by name.

### Reviewing PKGBUILDs

The mirror is one more place where a PKGBUILD could be tampered with, so
review before you build. At the confirmation prompt, `d` opens the diff
against the version you last built with mirraur, or against yay's, paru's or
pamac's clone of the package. If none of those exist, it shows the whole
PKGBUILD.

## Where files go

| What | Where |
|---|---|
| Builds | `/tmp/mirraur-<uid>/<pkgbase>/` when `/tmp` is a tmpfs, else `~/.cache/mirraur/build/<pkgbase>/` |
| PKGBUILDs fetched from the mirror | `~/.cache/mirraur/mirror.git` |
| Search index | `~/.cache/mirraur/index.json` |
| Built packages, with `--keep` / `KeepBuiltPkgs` | pacman's cache, `/var/cache/pacman/pkg/` |

When builds go to a tmpfs, each package's build directory is deleted after it
is installed. A failed build is kept until reboot, so you can look at it. For
very large builds (Chromium forks, `llvm-git`, …) use
`--builddir ~/.cache/mirraur/build`, since a tmpfs is half your RAM by default.

## Configuration

mirraur works without a config file. `mirraur --install` writes a commented
template to `~/.config/mirraur/config.toml` (or under `$XDG_CONFIG_HOME`), and
never overwrites an existing one. Every setting is commented out and shows its
default:

```toml
#mirror = "https://github.com/archlinux/aur.git"   # or "https://my-mirror.example/{pkgbase}.git"
#ignore = []                     # on top of IgnorePkg / IgnoreGroup in pacman.conf
#makepkg_args = []               # e.g. ["--nocheck"]
#sudo = "sudo"                   # or "doas", "run0"
#backend = "auto"                # "auto" (pamac if installed), "pamac" or "pacman"
#pamac = "pamac"
#builddir = "~/.cache/mirraur/build"
#clean_build = "auto"            # delete build files after install: "auto", true, false
#keep_built = false              # default: KeepBuiltPkgs from /etc/pamac.conf
#repo = "~/.cache/mirraur/mirror.git"
#review_dirs = ["{cache}/yay/{pkgbase}", "{cache}/paru/clone/{pkgbase}", "/var/tmp/pamac-build-{user}/{pkgbase}"]
```

The generated file explains each option in full.

## Compatibility with yay and pamac

mirraur is designed to be invisible to your regular AUR helper:

- It finds updates the same way: foreign packages grouped by package base,
  versions compared with `vercmp`.
- It never changes `pkgver`, `pkgrel` or `epoch`, so yay and pamac see exactly
  the version they expect.
- Upgrades keep each package's explicit/dependency install reason, and new AUR
  dependencies are installed as dependencies.
- It respects `IgnorePkg` and `IgnoreGroup` from `pacman.conf`.
- It only reads yay's, paru's and pamac's caches (for diffs) and never writes
  to them.

## Limitations

- **Dependencies by `provides` or from another package base.** The mirror is
  indexed by package base. A new dependency that is only a `provides`, or a
  split package of a *different* PKGBUILD, can't be resolved automatically
  (2.7% of AUR packages have one). mirraur names it; install its base first
  with `mirraur install <base>`.
- **Only PKGBUILDs come from the mirror.** Sources still download from their
  upstream URLs.
- **No AUR web data:** no votes, popularity, out-of-date flags, maintainers or
  comments.
- **Search** matches names only until the full index is built, and the mirror
  seems to keep branches of packages deleted from the AUR.

The full list is in [tests/CORNER_CASES.md](tests/CORNER_CASES.md#limitations).

## Testing

mirraur is tested against yay and pamac in a sandbox where every
`*.archlinux.org` host is blocked, without changing anything on the real
system. Results and every covered corner case:
[tests/CORNER_CASES.md](tests/CORNER_CASES.md). How the tests work and how to
run them: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Contributing

Bug reports and pull requests are welcome. Please read
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) first. It covers how the code is
organized and the compatibility rules a change must keep.

## License

[GNU General Public License v3.0](LICENSE)

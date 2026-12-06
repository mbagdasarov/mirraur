#!/usr/bin/env python3
"""Compare mirraur (archlinux.org blocked) with yay and pamac (normal AUR access).

  compare_with_yay.py --yay PATH --work DIR versions PKGBASE...
      Fake older installed versions of these packages, then compare what
      `yay -Qua`, `pamac checkupdates -a` and `mirraur checkupdates` report.
      --devel PKGBASE adds VCS packages at their PKGBUILD version and compares
      `pamac checkupdates -a --devel` with `mirraur checkupdates --devel`.

  compare_with_yay.py --yay PATH --work DIR build [--upgrade [BASE/]NAME[:dep]]... [--install NAME]...
      Fake older installed versions, let both tools really build the upgrades
      (and fresh installs), and compare the package files and pacman commands.

Nothing on the real system changes. Both tools see a fake copy of the local
pacman database (netjail.py --localdb) and get fake-sudo instead of sudo,
which records the pacman commands instead of running them. makepkg runs with
--nodeps for both, so nothing is installed for builds either.
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIRRAUR = HERE.parent / "mirraur"
NETJAIL = HERE / "netjail.py"
FAKESUDO = HERE / "fake-sudo"
FAKEPAMAC = HERE / "fake-pamac"
MIRROR = "https://github.com/archlinux/aur.git"

_loader = importlib.machinery.SourceFileLoader("mirraur", str(MIRRAUR))
_spec = importlib.util.spec_from_loader("mirraur", _loader)
mr = importlib.util.module_from_spec(_spec)
sys.modules["mirraur"] = mr
_loader.exec_module(mr)


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ------------------------------------------------------------ test fixtures

def fetch_history(repo: Path, bases: list[str], depth: int = 20) -> list[str]:
    if not (repo / "HEAD").exists():
        sh(["git", "init", "--bare", "-q", str(repo)])
    pending = list(dict.fromkeys(bases))
    missing = []
    while pending:
        r = sh(["git", "--git-dir", str(repo), "fetch", "-q", f"--depth={depth}", "--no-tags", MIRROR,
                *[f"+refs/heads/{b}:refs/heads/{b}" for b in pending]], env=mr.GIT_ENV)
        if r.returncode == 0:
            break
        m = re.search(r"couldn't find remote ref refs/heads/(\S+)", r.stderr)
        if not m:
            raise SystemExit(r.stderr)
        pending.remove(m.group(1))
        missing.append(m.group(1))
    return missing


def versions_of(repo: Path, base: str):
    """(current SrcInfo, previous different SrcInfo or None) from the mirror history."""
    shas = sh(["git", "--git-dir", str(repo), "rev-list", f"refs/heads/{base}"]).stdout.split()
    infos = []
    for s in shas:
        t = sh(["git", "--git-dir", str(repo), "show", f"{s}:.SRCINFO"])
        if t.returncode == 0:
            infos.append(mr.SrcInfo(t.stdout))
    if not infos:
        return None, None
    cur = infos[0]
    old = next((i for i in infos[1:] if i.version != cur.version), None)
    return cur, old


def make_fake_db(dst: Path, entries: list[tuple[str, str, str, int]]) -> None:
    """Copy the real local db and add/replace (name, version, base, reason) entries."""
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree("/var/lib/pacman/local", dst, symlinks=True)
    names = {e[0] for e in entries}
    for d in dst.iterdir():
        desc = d / "desc"
        if desc.is_file() and (mr.read_desc(desc).get("NAME") or [""])[0] in names:
            shutil.rmtree(d)
    for name, ver, base, reason in entries:
        d = dst / f"{name}-{ver}"
        d.mkdir()
        fields = {"NAME": name, "VERSION": ver, "BASE": base, "DESC": "fake test entry",
                  "ARCH": "x86_64", "BUILDDATE": "1700000000", "INSTALLDATE": "1700000000",
                  "PACKAGER": "test", "SIZE": "1", "VALIDATION": "none"}
        if reason:
            fields["REASON"] = "1"
        (d / "desc").write_text("".join(f"%{k}%\n{v}\n\n" for k, v in fields.items()))
        (d / "files").write_text("%FILES%\n\n")


def jail(cmd, work: Path, db: Path, tag: str, *, deny: bool, env: dict) -> subprocess.CompletedProcess:
    log = work / f"{tag}.out"
    full = [sys.executable, "-I", str(NETJAIL), *([] if deny else ["--no-deny"]),
            "--log", str(work / f"{tag}.hosts"), "--localdb", str(db), "--",
            "env", *[f"{k}={v}" for k, v in env.items()], *map(str, cmd)]
    with open(log, "w") as f:
        r = subprocess.run(full, stdout=f, stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL)
    r.stdout = log.read_text()
    return r


def envs(work: Path, sudo_log: Path | None = None):
    yay = {"XDG_CONFIG_HOME": work / "yay-config", "XDG_CACHE_HOME": work / "yay-cache"}
    mrr = {"XDG_CONFIG_HOME": work / "mr-config", "XDG_CACHE_HOME": work / "mr-cache"}
    if sudo_log:
        yay["FAKESUDO_LOG"] = sudo_log.with_name("yay-sudo.log")
        mrr["FAKESUDO_LOG"] = sudo_log.with_name("mr-sudo.log")
    for e in (yay, mrr):
        for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
            Path(e[k]).mkdir(parents=True, exist_ok=True)
    return yay, mrr


def hosts_report(work: Path, tag: str) -> list[str]:
    p = work / f"{tag}.hosts"
    hosts = sorted(set(p.read_text().split("\n")) - {""}) if p.exists() else []
    bad = [h for h in hosts if "archlinux.org" in h]
    print(f"  hosts mirraur contacted ({tag}): {', '.join(h.split()[1] for h in hosts) or 'none'}")
    print(f"  archlinux.org contact attempts: {len(bad)}" + (f"  !!! {bad}" if bad else "  (none, good)"))
    return bad


def parse_updates(text: str) -> dict[str, tuple[str, str]]:
    out = {}
    for line in text.splitlines():
        # "foo 1-1 -> 2-1" (yay, appends the age: " [3d4h]") or "foo  1-1 -> 2-1" (pamac/mirraur -q)
        m = re.match(r"^(\S+)\s+(\S+) -> (\S+)(?: \[[^\]]*\])?$",re.sub(r"\x1b\[[0-9;]*m", "", line).strip())
        if m:
            out[m.group(1)] = (m.group(2), m.group(3))
    return out


# ------------------------------------------------------------ versions test

def compare(label: str, ref: dict, mu: dict, names=None) -> int:
    names = set(ref) | set(mu) if names is None else names
    same = [n for n in names if n in ref and mu.get(n) == ref[n]]
    diffs = [n for n in sorted(names) if ref.get(n) != mu.get(n)]
    print(f"  vs {label}: {len(same)} identical (name, installed version, new version), {len(diffs)} different")
    for n in diffs:
        print(f"    DIFF {n}: {label}={ref.get(n)} mirraur={mu.get(n)}")
    return 1 if diffs else 0


def test_versions(a) -> int:
    work = a.work
    hist = work / "hist.git"
    bases = [b for arg in a.bases for b in (Path(arg[1:]).read_text().split() if arg.startswith("@") else [arg])]
    print(f"== fetching history of {len(bases) + len(a.devel)} pkgbases")
    missing = fetch_history(hist, bases + a.devel)
    repo_names = set(sh(["pacman", "-Slq"]).stdout.split())
    real = set(sh(["pacman", "-Qq"]).stdout.split())
    entries, skipped = [], []
    for b in bases:
        if b in missing or b in a.devel:
            continue
        cur, old = versions_of(hist, b)
        if not old:
            skipped.append(b)
            continue
        for n in old.pkgs:
            if n in cur.pkgs and n not in repo_names and n not in real:
                entries.append((n, old.version, b, 0))
    # VCS packages installed at the version their PKGBUILD states: only a real upstream
    # check (pkgver() on fresh sources) can find their updates.
    for b in a.devel:
        cur, _ = versions_of(hist, b)
        entries += [(n, cur.version, b, 0) for n in cur.pkgs if n not in real]
    make_fake_db(work / "db-versions", entries)
    print(f"== fake db: {len(entries)} packages from {len({e[2] for e in entries})} pkgbases "
          f"installed at their previous version ({len(skipped)} skipped: single version in history)"
          + (f", plus {len(a.devel)} VCS package(s) at their PKGBUILD version" if a.devel else ""))

    yay_env, mr_env = envs(work)
    db = work / "db-versions"
    devel = ["--devel"] if a.devel else []
    y = jail([a.yay, "-Qua"], work, db, "yay-check", deny=False, env=yay_env)
    pdir = work / "pamac-build"
    pdir.mkdir(exist_ok=True)
    pm = jail(["pamac", "checkupdates", "-a", "-q", *devel, "--builddir", pdir], work, db,
              "pamac-check", deny=False, env={"LC_ALL": "C"})
    m = jail([MIRRAUR, "checkupdates", "-q", *devel, "--builddir", work / "mr-build"], work, db,
             "mr-check", deny=True, env=mr_env)
    yu, pu, mu = parse_updates(y.stdout), parse_updates(pm.stdout), parse_updates(m.stdout)
    print(f"== updates found: yay -Qua {len(yu)}, pamac checkupdates -a {len(pu)}, "
          f"mirraur checkupdates {len(mu)}")
    rc = compare("pamac", pu, mu)
    # yay -Qua only covers the AUR, and can't judge VCS packages without its own commit records
    aur = {n for n in set(yu) | set(mu) if n not in repo_names}
    if a.devel:  # yay -Qua ran without --devel: leave VCS packages to the pamac comparison
        aur = {n for n in aur if not mr.VCS_RE.search(n)}
    rc |= compare("yay", yu, mu, aur)
    same = [n for n in mu if pu.get(n) == mu[n]]
    print(f"  among the identical: epoch {sum(1 for n in same if ':' in mu[n][1])}, "
          f"vcs {sum(1 for n in same if mr.VCS_RE.search(n))}, "
          f"split (base != name) {sum(1 for e in entries if e[0] in same and e[0] != e[2])}, "
          f"repo packages {sum(1 for n in same if n in repo_names)}")
    if hosts_report(work, "mr-check"):
        rc = 1
    return rc


# ------------------------------------------------------------ build test

def pkginfo(f: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in sh(["bsdtar", "-xOf", f, ".PKGINFO"]).stdout.splitlines():
        if " = " in line and not line.startswith("#"):
            k, v = line.split(" = ", 1)
            out.setdefault(k, []).append(v)
    return out


def filelist(f: str) -> list[str]:
    return sorted(x for x in sh(["bsdtar", "-tf", f]).stdout.split("\n") if x and not x.startswith("."))


def parse_sudo_log(p: Path):
    """[(op, flags, {name: file} or [names])] from fake-sudo records."""
    ops = []
    if not p.exists():
        return ops
    for line in p.read_text().splitlines():
        t = line.split()
        if t[:2] == ["pamac", "install"]:
            files = [x for x in t if ".pkg.tar" in x]
            flags = sorted(x for x in t[2:] if x.startswith("-") and x != "--no-confirm")
            if files:
                ops.append(("U", ["pamac-install", *flags],
                            {sh(["bsdtar", "-xOqf", f, ".PKGINFO"]).stdout.split("pkgname = ")[1].split()[0]: f
                             for f in files}))
            else:
                ops.append(("other", t, []))
            continue
        if "pacman" not in t:
            ops.append(("other", t, {}))
            continue
        t = t[t.index("pacman") + 1:]
        files = [x for x in t if ".pkg.tar" in x]
        flags = sorted(x for x in t if x.startswith("-") and x not in ("--", "--noconfirm"))
        rest = [x for x in t if not x.startswith("-") and ".pkg.tar" not in x]
        if files:
            ops.append(("U", flags, {sh(["pacman", "-Qqp", f]).stdout.strip(): f for f in files}))
        else:
            ops.append(("other", flags, rest))
    return ops


def summarize(ops):
    installed, reasons, other = {}, {}, []
    for op, flags, x in ops:
        if op == "U":
            for n, f in x.items():
                installed[n] = (f, [fl for fl in flags if fl != "-U"])
                if "--as-deps" in flags:
                    reasons[n] = ["--as-deps"]
        elif "-D" in flags:
            for n in x:
                reasons[n] = [fl for fl in flags if fl != "-D"]
        else:
            other.append((flags, x))
    return installed, reasons, other


def test_build(a) -> int:
    work = a.work
    hist = work / "hist.git"
    specs = []
    for s in a.upgrade:
        s, _, reason = s.partition(":")
        base, _, name = s.rpartition("/")
        specs.append((base or name, name, 1 if reason == "dep" else 0))
    fetch_history(hist, [b for b, _, _ in specs])
    entries = []
    print("== fake installed (older) versions:")
    for base, name, reason in specs:
        cur, old = versions_of(hist, base)
        if not old:
            raise SystemExit(f"{base}: no older version in mirror history")
        entries.append((name, old.version, base, reason))
        print(f"  {name:28} {old.version:24} (now {cur.version}){'  [installed as dependency]' if reason else ''}")
    db = work / "db-build"
    make_fake_db(db, entries)

    for f in ("yay-sudo.log", "mr-sudo.log"):
        (work / f).unlink(missing_ok=True)
    yay_env, mr_env = envs(work, work / "x.log")
    # Separate, empty gpg keyrings per tool (your ~/.gnupg is untouched); keyserver
    # traffic goes through the jail's proxy so it shows up in the host log.
    for e, name in ((yay_env, "yay-gnupg"), (mr_env, "mr-gnupg")):
        g = work / name
        shutil.rmtree(g, ignore_errors=True)
        g.mkdir(mode=0o700)
        (g / "dirmngr.conf").write_text("honor-http-proxy\n")
        e["GNUPGHOME"] = g
    cfgdir = Path(mr_env["XDG_CONFIG_HOME"]) / "mirraur"
    cfgdir.mkdir(parents=True, exist_ok=True)
    (cfgdir / "config.toml").write_text(
        f'sudo = "{FAKESUDO}"\npamac = "{FAKEPAMAC}"\nbackend = "{a.backend}"\n'
        f'makepkg_args = ["--nodeps"]\nbuilddir = "{work}/mr-build"\n'
        # keep built packages (they get "copied" to the pacman cache via fake-sudo) to compare
        # them, and the build dirs, even when --work is on a tmpfs
        'keep_built = true\nclean_build = false\n')
    (work / "yay-build").mkdir(exist_ok=True)
    yay_common = ["--noconfirm", "--sudo", FAKESUDO, "--mflags", "--nodeps", "--noremovemake",
                  "--builddir", work / "yay-build", "--answerdiff", "None", "--answerclean", "None"]

    print("== mirraur --dry-run upgrade (archlinux.org blocked)")
    d = jail([MIRRAUR, "upgrade", "--no-confirm", "--dry-run"], work, db, "mr-dryrun", deny=True, env=mr_env)
    print("  " + "\n  ".join(d.stdout.rstrip().splitlines()))

    # gpg's dirmngr resolves keyserver names itself, which the jail (no DNS) blocks, so
    # fetch the needed signing keys outside the jail once and give both tools a copy.
    mirror_repo = Path(mr_env["XDG_CACHE_HOME"]) / "mirraur" / "mirror.git"
    bases = re.findall(r"^\s+(\S+)\s+\(mirror commit", d.stdout, re.M)
    keys = set()
    for b in bases + list(a.install):
        t = sh(["git", "--git-dir", str(mirror_repo), "show", f"refs/heads/{b}:.SRCINFO"])
        if t.returncode != 0:
            fetch_history(hist, [b], depth=1)
            t = sh(["git", "--git-dir", str(hist), "show", f"refs/heads/{b}:.SRCINFO"])
        keys |= set(mr.SrcInfo(t.stdout).get(None, "validpgpkeys"))
    if keys:
        print(f"== pre-importing {len(keys)} PGP keys into both test keyrings (outside the jail)")
        for e in (yay_env, mr_env):
            genv = {**os.environ, "GNUPGHOME": str(e["GNUPGHOME"])}
            # A dirmngr left over from a jailed run would have no network; restart it out here,
            # and stop it again so the jailed runs don't reuse this unjailed one.
            sh(["gpgconf", "--kill", "all"], env=genv)
            r = sh(["gpg", "--recv-keys", *sorted(keys)], env=genv)
            sh(["gpgconf", "--kill", "all"], env=genv)
            if r.returncode != 0:
                print("  key import failed:", r.stderr.strip().splitlines()[-1:])

    print("== yay -Sua (real AUR) ...", flush=True)
    jail([a.yay, "-Sua", *yay_common], work, db, "yay-upgrade", deny=False, env=yay_env)
    print("== mirraur upgrade (archlinux.org blocked) ...", flush=True)
    jail([MIRRAUR, "upgrade", "--no-confirm"], work, db, "mr-upgrade", deny=True, env=mr_env)
    for p in a.install:
        print(f"== yay -S {p} / mirraur install {p} ...", flush=True)
        jail([a.yay, "-S", *yay_common, p], work, db, f"yay-install-{p}", deny=False, env=yay_env)
        jail([MIRRAUR, "install", "--no-confirm", p], work, db, f"mr-install-{p}", deny=True, env=mr_env)

    yi, yr, yo = summarize(parse_sudo_log(work / "yay-sudo.log"))
    mi, mrs, mo = summarize(parse_sudo_log(work / "mr-sudo.log"))
    rc = 0
    print("\n== results")
    print(f"  {'package':30} {'yay built':26} {'mirraur built':26} pkg contents")
    for n in sorted(set(yi) | set(mi)):
        yv = pkginfo(yi[n][0])["pkgver"][0] if n in yi else "-"
        mv = pkginfo(mi[n][0])["pkgver"][0] if n in mi else "-"
        verdict = ""
        if n in yi and n in mi:
            pa, pb = pkginfo(yi[n][0]), pkginfo(mi[n][0])
            diff = sorted(k for k in set(pa) | set(pb) if k != "builddate" and pa.get(k) != pb.get(k))
            fl = filelist(yi[n][0]) == filelist(mi[n][0])
            verdict = "identical" if not diff and fl else f"DIFFERS: {diff}{'' if fl else ' + file list'}"
            if diff or not fl:
                rc = 1
        else:
            rc = 1
            verdict = "ONLY ONE TOOL BUILT IT"
        print(f"  {n:30} {yv:26} {mv:26} {verdict}")

    print(f"\n  install reason handling (mirraur backend: {a.backend}):")
    for n in sorted(set(yi) | set(mi)):
        y = (yi.get(n, (None, []))[1], yr.get(n, []))
        m = (mi.get(n, (None, []))[1], mrs.get(n, []))
        print(f"  {n:30} yay: -U {y[0] or '[]'} -D {y[1] or '[]'}   mirraur: -U {m[0] or '[]'} -D {m[1] or '[]'}")
    print(f"\n  other root commands yay ran: {yo or 'none'}")
    print(f"  other root commands mirraur ran: {mo or 'none'}")

    print("\n  commit built (yay's AUR clone vs mirraur's mirror commit):")
    mirror_repo = Path(mr_env["XDG_CACHE_HOME"]) / "mirraur" / "mirror.git"
    for base in sorted({p for p in os.listdir(work / "mr-build")}):
        yc = sh(["git", "-C", str(work / "yay-build" / base), "rev-parse", "HEAD"]).stdout.strip()
        mc = sh(["git", "--git-dir", str(mirror_repo), "rev-parse", "--verify", "-q",
                 f"refs/mirraur/built/{base}"]).stdout.strip()
        print(f"  {base:30} {yc[:12] or '-':14} {mc[:12] or '-':14} {'same' if yc and yc == mc else 'DIFFERENT'}")

    for e in (yay_env, mr_env):
        sh(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": str(e["GNUPGHOME"])})
    for tag in ["mr-dryrun", "mr-upgrade", *[f"mr-install-{p}" for p in a.install]]:
        if hosts_report(work, tag):
            rc = 1
    return rc


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yay", required=True, type=Path)
    p.add_argument("--work", required=True, type=Path)
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("versions")
    v.add_argument("bases", nargs="+", help="pkgbases, or @file with one per line")
    v.add_argument("--devel", action="append", default=[], metavar="PKGBASE",
                   help="VCS package to install at its PKGBUILD version, to test --devel checks")
    b = sub.add_parser("build")
    b.add_argument("--upgrade", action="append", default=[])
    b.add_argument("--install", action="append", default=[])
    b.add_argument("--backend", choices=["pamac", "pacman"], default="pamac",
                   help="what mirraur installs with (default: pamac, via the recording fake-pamac)")
    a = p.parse_args()
    a.work = a.work.resolve()
    a.work.mkdir(parents=True, exist_ok=True)
    return test_versions(a) if a.cmd == "versions" else test_build(a)


if __name__ == "__main__":
    sys.exit(main())

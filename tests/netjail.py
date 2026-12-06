#!/usr/bin/env python3
"""Run a command with no network except through a logging, filtering HTTP proxy.

    netjail.py [--deny DOMAIN]... [--no-deny] [--log FILE] [--localdb DIR] -- CMD...

The command runs in a bubblewrap sandbox with its own empty network namespace,
so it cannot reach anything directly. A forwarder inside the sandbox exposes
127.0.0.1:<port> and passes connections over a unix socket to a proxy running
outside. That proxy refuses denied domains (default: archlinux.org and every
subdomain) and logs every host the command tries to reach. Tools that ignore
the proxy variables simply get no network.

--localdb DIR bind-mounts DIR over /var/lib/pacman/local inside the sandbox,
so pacman (and anything built on it) sees a fake set of installed packages.

Sandbox backends: if your user has subordinate ids (/etc/subuid, newuidmap),
`unshare` builds a user namespace that maps a full range of ids. That lets
makepkg's fakeroot chown files to root, which many PKGBUILDs need. Without
subordinate ids it falls back to bubblewrap, where only your own uid exists.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

PORT = 3128


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


# ---------------------------------------------------------------- outer proxy

def run_proxy(sock_path: str, deny: list[str], log_path: str, ready: threading.Event) -> None:
    log = open(log_path, "a", buffering=1)

    def denied(host: str) -> bool:
        host = host.lower().rstrip(".")
        return any(host == d or host.endswith("." + d) for d in deny)

    async def handle(reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except Exception:
            writer.close()
            return
        lines = head.split(b"\r\n")
        method, target, version = lines[0].decode("latin-1").split(" ", 2)
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            host, port = host.strip("[]"), int(port)
        else:
            u = urlsplit(target)
            host, port = u.hostname or "", u.port or 80
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            rest = [l for l in lines[1:] if not l.lower().startswith(b"proxy-")]
            head = f"{method} {path} {version}".encode() + b"\r\n" + b"\r\n".join(rest)

        if denied(host):
            log.write(f"DENY  {host}:{port}\n")
            writer.write(b"HTTP/1.1 403 Forbidden (netjail)\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        try:
            up_r, up_w = await asyncio.open_connection(host, port)
        except OSError as e:
            log.write(f"FAIL  {host}:{port} {e}\n")
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            writer.close()
            return
        log.write(f"ALLOW {host}:{port}\n")
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
        else:
            up_w.write(head)
        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))

    async def main():
        server = await asyncio.start_unix_server(handle, path=sock_path)
        ready.set()
        async with server:
            await server.serve_forever()

    asyncio.run(main())


# ---------------------------------------------------------------- inner side

def inner(sock_path: str, cmd: list[str]) -> int:
    ready = threading.Event()

    async def handle(reader, writer):
        try:
            ur, uw = await asyncio.open_unix_connection(sock_path)
        except OSError:
            writer.close()
            return
        await asyncio.gather(pipe(reader, uw), pipe(ur, writer))

    async def main():
        server = await asyncio.start_server(handle, "127.0.0.1", PORT)
        ready.set()
        async with server:
            await server.serve_forever()

    threading.Thread(target=lambda: asyncio.run(main()), daemon=True).start()
    ready.wait(10)
    proxy = f"http://127.0.0.1:{PORT}"
    env = dict(os.environ)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env[k] = proxy
    env["no_proxy"] = env["NO_PROXY"] = ""
    env["NETJAIL"] = "1"
    return subprocess.run(cmd, env=env).returncode


def subids(path: str, user: str) -> tuple[int, int] | None:
    try:
        for line in open(path):
            name, start, count = line.strip().split(":")
            if name in (user, str(os.getuid())):
                return int(start), int(count)
    except (OSError, ValueError):
        pass
    return None


def unshare_cmd(localdb: str | None) -> list[str] | None:
    """unshare prefix with full id mapping, or None if not available."""
    import pwd
    user = pwd.getpwuid(os.getuid()).pw_name
    su, sg = subids("/etc/subuid", user), subids("/etc/subgid", user)
    uid, gid = os.getuid(), os.getgid()
    if not (su and sg and shutil.which("newuidmap") and shutil.which("unshare")
            and su[1] > uid and sg[1] > gid):
        return None

    def maps(me: int, start: int, count: int) -> list[str]:
        # inner 0..me-1 -> subids, inner me -> me (so files stay yours), inner me+1.. -> subids
        return [f"0:{start}:{me}", f"{me}:{me}:1", f"{me + 1}:{start + me}:{count - me - 1}"]

    cmd = ["unshare", *[f"--map-users={m}" for m in maps(uid, *su)],
           *[f"--map-groups={m}" for m in maps(gid, *sg)],
           "--net", "--mount", "--setuid", "0", "--setgid", "0", "--", "sh", "-c",
           'ip link set lo up && { [ -z "$1" ] || mount --bind "$1" /var/lib/pacman/local; } && shift '
           f'&& exec setpriv --reuid={uid} --regid={gid} --clear-groups "$@"',
           "sh", localdb or ""]
    return cmd


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "--inner":
        return inner(sys.argv[2], sys.argv[3:])

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--deny", action="append", help="domain to block, with subdomains (default: archlinux.org)")
    p.add_argument("--no-deny", action="store_true", help="block nothing, only log")
    p.add_argument("--log", default=None, help="append contacted hosts here (default: stderr summary only)")
    p.add_argument("--localdb", help="directory to mount over /var/lib/pacman/local")
    p.add_argument("--backend", choices=["auto", "unshare", "bwrap"], default="auto")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        p.error("no command given")
    deny = [] if a.no_deny else (a.deny or ["archlinux.org"])

    tmp = tempfile.mkdtemp(prefix="netjail-")
    sock = os.path.join(tmp, "proxy.sock")
    log = a.log or os.path.join(tmp, "hosts.log")
    ready = threading.Event()
    threading.Thread(target=run_proxy, args=(sock, deny, log, ready), daemon=True).start()
    ready.wait(10)

    localdb = os.path.abspath(a.localdb) if a.localdb else None
    prefix = unshare_cmd(localdb) if a.backend in ("auto", "unshare") else None
    if prefix is None:
        if a.backend == "unshare":
            p.error("unshare backend needs /etc/subuid + /etc/subgid entries and newuidmap")
        prefix = ["bwrap", "--dev-bind", "/", "/", "--unshare-net", "--die-with-parent"]
        if localdb:
            prefix += ["--bind", localdb, "/var/lib/pacman/local"]
        prefix.append("--")
    rc = subprocess.run([*prefix, sys.executable, "-I", os.path.abspath(__file__),
                         "--inner", sock, *cmd]).returncode
    if not a.log:
        with open(log) as f:
            hosts = sorted(set(f.read().splitlines()))
        print("netjail: contacted hosts:\n  " + ("\n  ".join(hosts) or "(none)"), file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())

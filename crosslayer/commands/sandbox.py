"""``crosslayer sandbox -- COMMAND``: run experiments whose adapter, RTL or logs you do not trust.

The command runs in a container without network, privileges or a writable file
system. It sees the current directory read-only and writes only to ``--out``.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import uuid
from pathlib import Path

from crosslayer.core.errors import ConfigError

IMAGE = "crosslayer"
COMMANDS = ("run", "suite", "mutate")
"""Commands that take ``--out`` and need nothing else to write to."""


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("sandbox", help="run an experiment, suite or mutation campaign in a locked-down container",
                       usage="crosslayer sandbox [--image IMAGE] [--out DIR] [--memory M] [--cpus N] -- run|suite|mutate FILE ...")
    p.add_argument("--image", default=IMAGE, help=f"image that holds CrossLayer (default: {IMAGE}; build it with `docker build -t {IMAGE} .`)")
    p.add_argument("--out", type=Path, default=Path("runs"), help="the only directory it may write to (default: runs/)")
    p.add_argument("--memory", default="4g", help="most memory it may use (default: 4g)")
    p.add_argument("--cpus", default="2", help="most processors it may use (default: 2)")
    p.add_argument("command", nargs="+", metavar="COMMAND", help="the crosslayer command, after --, without --out")
    p.set_defaults(func=run)


def docker_command(args: argparse.Namespace, name: str, here: Path) -> list[str]:
    user = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
    return [
        "docker", "run", "--rm", "--init", "--name", name,
        "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
        "--memory", args.memory, "--memory-swap", args.memory, "--cpus", args.cpus, *user,
        "--mount", f"type=bind,src={here},dst=/work,readonly", "--mount", f"type=bind,src={args.out.resolve()},dst=/out",
        "--workdir", "/work", "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTHONPATH=/work", "--env", "CROSSLAYER_BUILD",
        "--entrypoint", "python", args.image, "-m", "crosslayer", *args.command, "--out", "/out",
    ]


def run(args: argparse.Namespace) -> int:
    if args.command[0] not in COMMANDS:
        raise ConfigError(f"runs only {', '.join(COMMANDS)}; other commands do not execute the system under test", location="sandbox")
    if any(a == "--out" or a.startswith("--out=") for a in args.command):
        raise ConfigError("give --out before the --", location="sandbox")
    here = Path.cwd()
    if "," in str(here) or "," in str(args.out.resolve()):
        raise ConfigError("Docker cannot mount a path with a comma", location="sandbox")
    args.out.mkdir(parents=True, exist_ok=True)
    name = f"crosslayer-sandbox-{uuid.uuid4().hex[:12]}"
    try:
        code = subprocess.run(docker_command(args, name, here)).returncode
    except FileNotFoundError as exc:
        raise ConfigError("needs `docker` on PATH", location="sandbox") from exc
    except KeyboardInterrupt:
        subprocess.run(["docker", "kill", name], capture_output=True)
        raise
    return 3 if code in (125, 126, 127, 137) else code  # Docker's own errors, and a container that was killed

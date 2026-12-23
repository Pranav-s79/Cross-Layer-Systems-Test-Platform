"""``crosslayer sign``: vouch for run bundles with an SSH key."""

from __future__ import annotations

import argparse
from pathlib import Path


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("sign", help="sign bundles with an SSH key; check them with `crosslayer verify --signers FILE`")
    p.add_argument("bundles", type=Path, nargs="+", metavar="BUNDLE", help="bundle directories, or directories of bundles")
    p.add_argument("--key", type=Path, required=True, metavar="FILE",
                   help="an SSH private key, or the public key of one that ssh-agent holds")
    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.artifacts.signing import sign_bundle
    from crosslayer.core.errors import ConfigError
    from crosslayer.core.results.index import find_bundles

    for path in args.bundles:
        found = find_bundles(path)
        if not found:
            raise ConfigError("no run bundles found", location=str(path))
        for bundle in found:
            print(f"signed  {sign_bundle(bundle, args.key)}")
    return 0

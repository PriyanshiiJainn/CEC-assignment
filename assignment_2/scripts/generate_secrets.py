#!/usr/bin/env python3
"""Generate the keys used by the Edge and Cloud containers (run once on the VM).

    secrets/edge_cloud_key   256-bit AES-GCM key shared by Edge and Cloud
    secrets/pseudonym_key    256-bit HMAC key - Edge only (pseudonymisation)
    secrets/edge_api_token   bearer token for clients of the Edge API

Keys are random (os.urandom via `secrets`), never committed (see .gitignore)
and mounted into the containers as Docker secrets under /run/secrets.
"""
import argparse
import os
import secrets
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = {
    "edge_cloud_key": lambda: secrets.token_hex(32),
    "pseudonym_key": lambda: secrets.token_hex(32),
    "edge_api_token": lambda: secrets.token_urlsafe(32),
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rotate", action="store_true", help="overwrite existing keys (key rotation)")
    args = ap.parse_args()

    out = ROOT / "secrets"
    out.mkdir(exist_ok=True)
    os.chmod(out, stat.S_IRWXU)                       # 0700: only the owner can enter
    for name, make in SECRETS.items():
        path = out / name
        if path.exists() and not args.rotate:
            print(f"keep     {path.relative_to(ROOT)}")
            continue
        path.write_text(make() + "\n", encoding="utf-8")
        # 0644 inside a 0700 directory: other host users cannot reach the file, but
        # the non-root user inside the container can read the bind-mounted secret.
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        print(f"created  {path.relative_to(ROOT)}")
    print("Done. Never commit or share the secrets/ folder.")


if __name__ == "__main__":
    main()

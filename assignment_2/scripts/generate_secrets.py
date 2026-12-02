#!/usr/bin/env python3
"""Makes the keys for the containers (run once).

    secrets/edge_cloud_key   AES key (edge + cloud)
    secrets/pseudonym_key    key for hashing patient ids (edge only)
    secrets/edge_api_token   token for calling the edge API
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
    os.chmod(out, stat.S_IRWXU)                       # only owner can access
    for name, make in SECRETS.items():
        path = out / name
        if path.exists() and not args.rotate:
            print(f"keep     {path.relative_to(ROOT)}")
            continue
        path.write_text(make() + "\n", encoding="utf-8")
        # 0644 so the user in the container can read it
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        print(f"created  {path.relative_to(ROOT)}")
    print("Done. Never commit or share the secrets/ folder.")


if __name__ == "__main__":
    main()

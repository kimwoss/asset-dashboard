"""Compare immutable published ciphertext with the collected file, then test the UI merge."""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import crypto_util


def verify(commit):
    root = Path("docs/data")
    for attempt in range(4):
        try:
            url = f"https://raw.githubusercontent.com/kimwoss/asset-dashboard/{commit}/live.enc"
            with urllib.request.urlopen(url, timeout=12) as response:
                remote = response.read()
            if remote.strip() == (root / "live.enc").read_bytes().strip():
                break
        except OSError:
            pass
        time.sleep(3)
    else:
        raise SystemExit("Published bytes could not be confirmed")
    password = crypto_util.get_passphrase()
    data = {"live": json.loads(crypto_util.decrypt_bytes(remote.decode(), password)),
            "snap": json.loads(crypto_util.decrypt_bytes((root / "latest.enc").read_text(), password))}
    result = subprocess.run(["node", "tools/verify-ledger.cjs"], input=json.dumps(data),
                            text=True, env={"PATH": os.environ["PATH"]}, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise SystemExit("Ledger verification incomplete")


if __name__ == "__main__":
    verify(sys.argv[1])

"""Fetch one fixed build artifact with bounded, checksum-verified resumption."""
import hashlib
import http.client
import os
from pathlib import Path
import re
import stat
import sys
import time
import urllib.error
import urllib.request

url, filename, expected = sys.argv[1:]
if not url.startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", expected):
    raise SystemExit("invalid fixed artifact identity")
target = Path(filename)
partial = target.with_name(target.name + ".part")

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

for path in (target, partial):
    if path.is_symlink() or (path.exists() and not stat.S_ISREG(path.lstat().st_mode)):
        raise SystemExit("refusing non-regular artifact path: " + str(path))
if target.exists():
    if digest(target) != expected:
        raise SystemExit("existing build artifact has the wrong SHA256")
    raise SystemExit(0)

for attempt in range(1, 4):
    if partial.exists() and digest(partial) == expected:
        os.replace(partial, target)
        break
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "TAFFISH-Seurat-fixed-build-source/6.0.1", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    print(f"Fetching {url}: attempt={attempt}, resume_bytes={offset}", flush=True)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45) as response:
            if not response.geturl().startswith("https://"):
                raise ValueError("refusing an HTTPS downgrade")
            resumed = response.status == 206
            if resumed:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or int(match[1]) != offset or int(match[2]) + 1 != int(match[3]):
                    raise ValueError("invalid resumed Content-Range")
                total = int(match[3])
            elif response.status == 200:
                offset = 0
                total = int(response.headers["Content-Length"]) if response.headers.get("Content-Length") else None
            else:
                raise ValueError("unexpected HTTP status")
            deadline = time.monotonic() + 900
            progress = offset
            with partial.open("ab" if resumed else "wb") as output:
                while block := response.read(1024 * 1024):
                    output.write(block)
                    offset += len(block)
                    if offset - progress >= 4 * 1024 * 1024:
                        print(f"Downloaded {offset} bytes", flush=True)
                        progress = offset
                    if time.monotonic() > deadline:
                        raise TimeoutError("bounded artifact attempt timed out; partial retained")
            if total is not None and offset != total:
                raise OSError("truncated fixed artifact; partial retained")
        if digest(partial) != expected:
            raise ValueError("fixed artifact SHA256 mismatch; refusing installation")
        os.replace(partial, target)
        break
    except (OSError, urllib.error.URLError, http.client.IncompleteRead) as error:
        print(f"Artifact attempt {attempt} failed: {error}", file=sys.stderr, flush=True)
        if attempt == 3:
            raise
        time.sleep(attempt)
else:
    raise SystemExit("fixed artifact was not downloaded")
print(f"Verified SHA256 {expected}: {target.name}", flush=True)

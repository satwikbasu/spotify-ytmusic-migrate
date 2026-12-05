"""Smoke test for a built Ferry: start it as the browser would start the native host.

usage: python packaging/smoke_native_host.py <command...>
  e.g. python packaging/smoke_native_host.py dist/Ferry/Ferry.exe --native-host

Sends one framed {"type": "hello"} message on stdin, exactly like the browser
extension, and expects the host's "hello_ack" back (with no app running it
also says "app_unavailable"). Exits non-zero if the packaged app cannot start
in host mode, which would break the extension. Needs no display.
"""

import json
import struct
import subprocess
import sys
import threading

TIMEOUT_S = 60


def main(cmd) -> int:
    cmd = list(cmd) + ["chrome-extension://bamfnfeochhdfijpkdkmbiddnndmhgif/"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    body = json.dumps({"v": 1, "type": "hello", "ext_version": "0.0.0"}).encode()
    proc.stdin.write(struct.pack("<I", len(body)) + body)
    proc.stdin.flush()
    replies = []

    def read():
        while True:
            head = proc.stdout.read(4)
            if len(head) < 4:
                return
            (size,) = struct.unpack("<I", head)
            replies.append(json.loads(proc.stdout.read(size)))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(TIMEOUT_S)
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    for reply in replies:
        print("reply:", reply)
    if not replies or replies[0].get("type") != "hello_ack":
        print("FAIL: no hello_ack from the native host", file=sys.stderr)
        print(proc.stderr.read().decode(errors="replace")[-2000:], file=sys.stderr)
        return 1
    print("OK: native host answered")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))

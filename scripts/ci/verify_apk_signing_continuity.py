#!/usr/bin/env python3
"""Verify APK v1/v2/v3 signatures and enforce signer-certificate continuity."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

DIGEST_RE = re.compile(r"certificate SHA-256 digest:\s*([0-9a-fA-F:]+)", re.IGNORECASE)

def signer_digest(apk: Path) -> str:
    if not apk.is_file():
        raise ValueError(f"APK does not exist: {apk}")
    try:
        result = subprocess.run(["apksigner", "verify", "--verbose", "--print-certs", str(apk)],
            capture_output=True, text=True, timeout=30, check=False)
    except FileNotFoundError as exc:
        raise RuntimeError("Android apksigner is required; APK signature was not verified") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("apksigner verification timed out") from exc
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode:
        raise ValueError("APK signature verification failed: " + output.strip()[-1200:])
    match = DIGEST_RE.search(output)
    if not match:
        raise ValueError("apksigner verified no signer certificate SHA-256 digest")
    return match.group(1).replace(":", "").lower()

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True,
        help="SHA-256 fingerprint of the established CZ signing certificate (hex, colons optional)")
    parser.add_argument("--report", type=Path, help="Optional JSON report destination")
    args = parser.parse_args()
    expected = args.expected_sha256.replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        parser.error("--expected-sha256 must contain exactly 64 hexadecimal characters")
    try:
        actual = signer_digest(args.apk)
    except (RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if actual != expected:
        print(f"ERROR: APK signer changed: actual={actual}; expected={expected}", file=sys.stderr)
        return 1
    report = {
        "schema": 1,
        "result": "PASS",
        "apk": str(args.apk),
        "apk_sha256": hashlib.sha256(args.apk.read_bytes()).hexdigest(),
        "signer_certificate_sha256": actual,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

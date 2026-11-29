"""Run the pinned reference case with two user-supplied ntfy binaries."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path, help="Linux amd64 ntfy 2.31.1 binary")
    parser.add_argument("candidate", type=Path, help="Linux amd64 ntfy 2.32.0 binary")
    parser.add_argument("logs", type=Path, help="new directory for the run's logs")
    args = parser.parse_args()
    reference = json.loads((ROOT / "reference" / "expected.json").read_text())
    for binary, expected in zip((args.old, args.candidate), reference["binaries"]):
        with binary.open("rb") as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected["sha256"]:
            parser.error(f"{binary}: hash differs from the recorded {expected['version']} binary")

    run = subprocess.run(
        [sys.executable, "-B", str(ROOT / "resume.py"),
         str(args.old.resolve()), str(args.candidate.resolve()), str(args.logs.resolve())],
        check=True, stdout=subprocess.PIPE,
    )
    actual = json.loads(run.stdout)
    # The immediate poll probe is timing-dependent. It is diagnostic only.
    for field in ("retained_cache", "pre_upgrade_snapshot"):
        if actual[field] != reference[field]:
            print(json.dumps(actual, indent=2, sort_keys=True))
            raise SystemExit(f"reference mismatch: {field}")
    print(json.dumps(actual, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

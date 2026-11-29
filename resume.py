"""Check a subscriber's saved message ID across two isolated rollback paths."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlencode

from harness import publish, request, require, server, snapshot


def replay(port, cursor):
    query = urlencode({"poll": 1, "since": cursor})
    status, payload = request(port, "GET", f"/rehearsal/json?{query}")
    require(status == 200, f"poll returned {status}")
    return [(row["id"], row["message"]) for line in payload.splitlines()
            if (row := json.loads(line)).get("event") == "message"]


def compare(actual, expected, already_seen):
    observed = dict(actual)
    return {
        "expected": len(expected),
        "received": len(actual),
        "missing": sorted(text for mid, text in expected.items() if observed.get(mid) != text),
        "previously_seen_returned": sorted(text for mid, text in actual if mid in already_seen),
        "unexpected": sorted(text for mid, text in actual if mid not in expected and mid not in already_seen),
        "duplicate_ids": len(actual) - len(observed),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("logs", type=Path)
    args = parser.parse_args()
    args.logs.mkdir(parents=True, exist_ok=False)
    old, new = args.old.resolve(strict=True), args.candidate.resolve(strict=True)
    result = {"binaries": [{
        "version": subprocess.check_output([binary, "--version"], text=True).strip(),
        "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
    } for binary in (old, new)]}

    with TemporaryDirectory() as temp:
        cache, backup, retained = [Path(temp) / n for n in ("cache.db", "before.db", "retained.db")]
        with server(old, cache, args.logs / "01-baseline.log") as (_, port, healthy):
            require(healthy == 200, "baseline not healthy")
            base = publish(port, "seen-before-upgrade")
            require(replay(port, "all") == [(base, "seen-before-upgrade")], "baseline poll mismatch")
        snapshot(cache, backup)
        with server(new, cache, args.logs / "02-candidate.log") as (_, port, healthy):
            require(healthy == 200, "candidate not healthy")
            # Capture the candidate behavior before changing the test timing.
            probe_anchor = publish(port, "probe-anchor")
            probe_cursor = publish(port, "probe-cursor")
            probe_messages = replay(port, probe_cursor)
            result["immediate_cursor_probe"] = {
                "returned_prior_probe_message": probe_anchor in dict(probe_messages),
            }
            # Separate the workflow cursor from earlier, already seen writes.
            time.sleep(1.1)
            cursor = publish(port, "seen-on-candidate")
            require(dict(replay(port, "all")).get(cursor) == "seen-on-candidate", "cursor not seen")
            # Test the burst after the saved cursor exists; retries are not used.
            payloads = [f"pending-{i:02d}" for i in range(12)]
            with ThreadPoolExecutor(max_workers=4) as pool:
                acknowledged = dict(zip(pool.map(lambda msg: publish(port, msg), payloads), payloads))
            require(len(acknowledged) == len(payloads), "publish returned duplicate IDs")
            before = replay(port, cursor)
            require(len(before) == len(acknowledged) and dict(before) == acknowledged,
                    f"candidate replay differs: resume={compare(before, acknowledged, {base, cursor})}; full={[msg for _, msg in replay(port, 'all')]}")
        snapshot(cache, retained)
        seen = {base, cursor, probe_anchor, probe_cursor}
        for name, path in (("retained_cache", retained), ("pre_upgrade_snapshot", backup)):
            with server(old, path, args.logs / f"{name}.log") as (_, port, healthy):
                require(healthy == 200, f"{name} not healthy")
                full = replay(port, "all")
                resumed = replay(port, cursor)
                result[name] = {
                    "health_http": healthy,
                    "cursor_present_in_cache": cursor in dict(full),
                    "expected_burst_messages_in_full_cache": len(set(dict(full)) & acknowledged.keys()),
                    "resume": compare(resumed, acknowledged, seen),
                    "resume_order_matches_candidate": resumed == before,
                }
                post = publish(port, "new-write-after-rollback")
                result[name]["new_write_retrievable"] = dict(replay(port, "all")).get(post) == "new-write-after-rollback"

    kept, restored = result["retained_cache"], result["pre_upgrade_snapshot"]
    require(kept["resume"] == compare(before, acknowledged, seen)
            and kept["resume_order_matches_candidate"]
            and kept["expected_burst_messages_in_full_cache"] == 12,
            "retained cache did not match the candidate replay")
    require(not restored["cursor_present_in_cache"]
            and len(restored["resume"]["missing"]) == 12
            and restored["expected_burst_messages_in_full_cache"] == 0,
            "snapshot control did not match the expected write boundary")
    require(kept["new_write_retrievable"] and restored["new_write_retrievable"],
            "a branch could not accept a new write")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

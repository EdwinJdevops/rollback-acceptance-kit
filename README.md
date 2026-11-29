# Rollback Acceptance Kit

**Can a consumer resume from its saved position after a rollback and recover the writes the service acknowledged?**

This kit runs a pinned ntfy reference case in isolated, temporary SQLite caches on loopback. It exercises the same candidate acknowledgment set against two recovery procedures. Both are healthy and accept another write. Only the retained cache replays all 12 messages acknowledged by the candidate; the earlier snapshot replays none of them.

## Run

Use Python 3.10 or later and Linux amd64. Extract the official tarballs for [ntfy 2.31.1](https://github.com/binwiederhier/ntfy/releases/tag/v2.31.1) and [ntfy 2.32.0](https://github.com/binwiederhier/ntfy/releases/tag/v2.32.0) alongside this directory. The verifier checks the hashes against the binaries used for the reference run before executing either binary. A hash match identifies the reference bytes, it does not verify a publisher signature.

From this directory:

```sh
python3 -B verify.py ../ntfy_2.31.1_linux_amd64/ntfy ../ntfy_2.32.0_linux_amd64/ntfy ./run-logs
```

Use a new log directory for each run. The exit status verifies the outcome of both controls, including the expected loss in the snapshot control. The JSON provides the two separate observations. An immediate poll may return an already-seen message before rollback, and is recorded as a separate timing probe. For the main comparison, use the candidate's observed replay order as baseline; the burst executes with concurrent writers.

## Adapt to a real release

1. Choose one independently measurable customer workflow. Record the old and candidate revisions, expected recovery behavior, and the release owner.
2. Record stable acknowledgments outside the rollback target. Save the consumer's position where applicable. Agree whether order, duplicate delivery or both matter to that workflow.
3. Perform the customer-approved procedure in isolated staging. Compare the recovered results with the acknowledgment set. Verify a subsequent operation, separate from service health.
4. Report missing or repeated work, evidence coverage and any unknowns. Keep the test and the observed result with the release decision.

This package ships one reference workload. It does not integrate with ECS, infer a real application's correctness, or validate recovery under load. The code makes no cloud calls and carries no binary copies. See the [ntfy replay API](https://docs.ntfy.sh/subscribe/api/) for the reference interface.

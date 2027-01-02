"""Read the rollback stream samples without running either store."""

import json
from pathlib import Path

from eval.stream_metrics import percentiles


def peak(events):
    ends = [end for _, _, end in events]
    return max((sum(t - 0.1 < e <= t for e in ends) for t in ends), default=0)


def report(name):
    rows = [
        json.loads(line)
        for line in Path(__file__).with_name("results").joinpath(name).read_text().splitlines()
    ]
    for workers in (1, 4):
        for policy in ("immediate", "fixed", "jitter", "watch"):
            cases = [r for r in rows if r["workers"] == workers and r["policy"] == policy]
            if not cases:
                continue

            def lag(key, samples=cases):
                return percentiles([b - a for r in samples for a, b in r[key]])

            print(workers, policy, "insert", lag("insert"), "withdraw", lag("delete"))
            print(
                " scheduled withdrawal", percentiles([b - 3 for r in cases for a, b in r["delete"]])
            )
            for r in cases:
                print(
                    " commit, last insert",
                    round(r["delete"][0][0], 3),
                    round(r["insert"][-1][0], 3),
                )
                assert len(r["insert"]) == 800 and len(r["delete"]) == 16
                jobs = r["insert"] + r["delete"]
                print(
                    " tx/peak/jobs/deletes/recovery",
                    len(r["rollbacks"]),
                    peak(r["rollbacks"]),
                    r["retries"],
                    r["delete_retries"],
                    round(max(b for a, b in jobs if a <= 5) - 5, 2),
                )


if __name__ == "__main__":
    report("retry.jsonl")
    report("retry-mixed.jsonl")
    report("retry-watch.jsonl")

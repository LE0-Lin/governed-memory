"""Compare the pair walk with one synthetic root for each batch of closed IDs."""

import sys

from eval.history_plans import METHODS, PAIR, run

BATCH = """WITH RECURSIVE lost(id) AS (
    SELECT NULL::varchar
    UNION
    SELECT child.candidate_id FROM lost
    CROSS JOIN LATERAL (
        SELECT candidate_id FROM memory_dependencies
        WHERE lost.id IS NULL AND parent_version_id = ANY($1)
        UNION ALL
        SELECT d.candidate_id FROM fact_versions v
        CROSS JOIN LATERAL (
            SELECT candidate_id FROM memory_dependencies
            WHERE parent_version_id = v.id OFFSET 0
        ) d
        WHERE v.candidate_id = lost.id
    ) child
)
SELECT id FROM lost WHERE id IS NOT NULL"""

if __name__ == "__main__":
    METHODS.clear()
    METHODS.update(pair_walk=PAIR, batch_walk=BATCH)
    with open(sys.argv[1], "x", encoding="utf8", newline="\n") as out:
        run(out)

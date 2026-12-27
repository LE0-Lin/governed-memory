# Snapshot-rooted recursion follow-up

In the initial matrix with both narrow indexes, candidate-seeded recursion
cut 16-deep traversal time but lost to level traversal at 256 direct children.
Repeat on a fresh 10K and 1M instance of the same generator. Compare levels,
candidate recursion and recursion starting from the closed snapshot itself.
Keep ordinary parent and source indexes. Capture fresh plans for the wide
case. Rotate the three methods over nine measured calls after warm-up.
Compare all candidate sets to a fresh full recomputation. A leaf without
a version must still appear in the closure. Keep source and support loss
on their existing paths unless separately validated. Only adopt a new
snapshot walk if it reduces deep latency without a material wide regression.
Check SQL-level plan choice and committed ledger effects separately.
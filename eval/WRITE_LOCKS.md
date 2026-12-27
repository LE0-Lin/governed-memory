
## Paired confirmation

The sharded control varied across sequential runs. Before shipping, repeat
the baseline and combined revision in adjacent pairs with the same cells,
seed and three passes. Alternate which revision runs first on every pair.
Use a fresh Python process and schema for each cell. Report these new runs
separately, with the same acceptance checks, without further selection.
The combined revision joins source and candidate lookups on both staging
and approval and retains exclusive project locking for all decisions.

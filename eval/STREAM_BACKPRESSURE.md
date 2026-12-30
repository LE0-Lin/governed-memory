# Bounded admission follow-up

Repeat the 80/s synthetic feed with and without the same graph rollbacks,
twice per case. Use the time-ordered consumer and keep all 800 writes.
Before accepting a batch of four, pause at 32 pending jobs (four consumer
batches) and resume at 16. Check the project queue every 20 ms. Never
delay a withdrawal behind admission. Keep the same demand timestamps
and allow the producer to finish after second 10.

Compare SQL-to-edge time, scheduled arrival to first graph observation,
peak committed but unseen work and withdrawal lag with the open-loop
80/s trial. Report producer delay and overall finish time. Keep this
control in the workload driver unless it improves end-to-end service
without blocking governance actions.
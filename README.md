# Mini Production Platform

An incident drill for a fictional order service. A real HTTP server listens on
an ephemeral IPv4 loopback port. A sampler checks liveness, readiness and a
synthetic order receipt. The incident journal opens after consecutive observed
failures and resolves only after consecutive healthy samples.

Requires Python 3.10+ and local loopback sockets. No packages, credentials,
external services, network configuration, or persistent database are needed.
The lab doesn't take a target URL or bind outside loopback. It shuts the
listener down before returning. No orders are placed or data stored.

## Run a shift

```sh
python -B platform_lab.py shift.example.json
python -B -m unittest discover -v
```

The CLI prints JSON containing observations, incidents and sample coverage.
Ticks are ordered steps, not seconds. The bundled shift distinguishes three cases:

| Tick | Observation | What the journal does |
| --- | --- | --- |
| 3–4 | All three HTTP calls return 200, but the receipt total is wrong | Opens incident 1 at tick 4 |
| 5–8 | One good sample, one missing sample, then two consecutive good ones | The missed sample interrupts recovery; resolves at tick 8 |
| 9–12 | Liveness is still 200, readiness and order are 503; then two good samples | Opens incident 2 at tick 10 and resolves at tick 12 |

The covered sample count is 11 of 12. The missing tick is not counted as
observed health or failure. Errors reaching a local endpoint make the sample
unknown; if any check is missing, the journal resets both streaks and does not
change the current incident state. The reported incident ticks describe when
the thresholds were met, not exact start and end times of impact.

Exit codes: **0** if the last tick is healthy and no incident remains open,
**1** otherwise, **2** for an invalid file or failure to start the harness.

## Practice: change how much evidence is enough

Copy `shift.example.json` and set `recover_after` to **3**. Run the copy.
Predict first: will the first incident close before the readiness failures?
Compare the JSON. It remains incident 1 throughout, and the final sample is
healthy while the overall result exits **1**. No three consecutive healthy
ticks followed the last failure. Add one healthy tick to the end; now incident
1 resolves on tick 13 and the result exits **0**.

This is an in-memory lab, not a production deployment, an availability SLA, a
traffic generator, or a replacement for service monitoring.

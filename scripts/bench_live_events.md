# Live event schedules

Run from a checkout with the Freefall environment active.

```sh
python scripts/bench_live_events.py
python scripts/bench_live_events.py --scenario lost_reply --seed 1 --seed 9
```

This runs the real Live event and tool handlers with a fake backend and
an in-memory client. No Live connection is opened. The only action is a
fixed Tab command recorded in a list. A pass requires the expected number
of changes and replies with the correct call ID and outcome. A deliberately
lost reply is expected to be recorded as a delivery error. The same call
must not apply the action twice when redelivered.

For cancellation, redelivery and a lost reply, phase 0 is before scheduling
the tool body, 1 is after entering it, 2 is after the simulated state
change and 3 is after the first result. A cancellation before the change
must leave zero effects. A cancellation after it cannot undo that effect
and a resent call must not repeat it.

The other scenarios interrupt a partial transcript with and without a
following turn-complete, and feed the real frame pump bursts of synthetic
JPEGs. The phase varies the number of fragments or bursts. The seed varies
call IDs, redelivery counts and burst sizes. A fresh client, agent and
backend are created for every trial.

The default matrix is five scenarios, four phases and three seeds. The
JSON records per-trial counts, ordered fixture events and failures. Exit 1
flags a failed expectation or timeout. The clock orders fixture events.
Do not interpret it as network latency or the frame rate of a real model.
This does not test a vendor's actual reconnection protocol.

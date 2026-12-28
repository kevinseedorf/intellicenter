# IntelliCenter connection recovery

Development work based on [upstream v2.1.0](https://github.com/dwradcliffe/intellicenter/tree/74b8d9df5a4b20d359ea11725434db7eaf2e45a2). No release or deployment is implied.

## Behavior

- After startup, a lightweight read checks for replies every 60 seconds by default. A silent panel gets 30 seconds to answer the probe. Notifications alone do not establish that commands work. Retry delay tops out at five minutes.
- A stalled startup is retried. Slow startup can continue while responses arrive. Abandoned connections are detached and their pending callers fail.
- Complete messages are dispatched immediately, including when the following message or a UTF-8 character straddles reads. Home Assistant controls use the event loop.
- Before transmitting a queued SETPARAMLIST, check its age. At 10 seconds or more, discard the remaining queue and abort the connection to recover without replay. This is a conservative development threshold that can discard valid changes during a slow burst. It is checked when the queue advances, not a timer that guarantees recovery in 10 seconds. It cannot recall a command already transmitted.
- Rejected fire-and-forget requests and disconnected writes emit warnings. A service call returning does not establish the physical state. Check fresh controller feedback before retrying.
- Keep shutdown cleanup registered for the lifetime of a loaded entry. Retain the handler if platform unload fails.

## Attribution

Adapted and combined upstream proposals by briansteven for [event-loop writes](https://github.com/dwradcliffe/intellicenter/pull/51), [stream framing](https://github.com/dwradcliffe/intellicenter/pull/52) and [connection recovery and simulator](https://github.com/dwradcliffe/intellicenter/pull/53), and by gmisner for [platform unload](https://github.com/dwradcliffe/intellicenter/pull/44). This branch adds the queued control expiration policy, failure warnings, cleanup safeguards and regression tests. See the original proposals for independent review.

## Verification

In an isolated Python 3.13 environment run the following from the repository root.

```sh
python -m pip install -r requirements_test.txt
python -m pytest -q --cov=custom_components.intellicenter --cov-report=term-missing
```

The simulator listens only on loopback. The delayed-response test shortens the threshold, verifies that a queued ON never reaches the simulator, then sends a fresh OFF after reconnection. A separate clock test advances 36 seconds using the default policy.

Before field use, verify availability, resubscription, fresh pump telemetry and normal command latency against a controlled panel through an outage and reload. Check for a stale dashboard separately from a stale connection. Keep equipment schedules and protection settings unchanged. No automatic restart of Home Assistant is required by this design.

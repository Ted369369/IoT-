# Rules and alerts

A rule is a named expression evaluated against one device's most recent state.
When it holds long enough, an alert opens; when it stops holding, the alert
resolves. Rules live in the database and can be edited from the dashboard, the
REST API or `aether.cli rules import`.

## Anatomy

| Field | Meaning |
| ----- | ------- |
| `name` | Human label, used in messages |
| `expression` | The condition (see below) |
| `target` | fnmatch glob over device ids; comma-separated for several (`ESP-*, PLC-*`) |
| `severity` | `info` \| `warning` \| `critical` |
| `enabled` | Disabled rules are skipped entirely |
| `for_seconds` | The condition must hold continuously this long before firing |
| `cooldown_seconds` | Minimum gap between consecutive firings for the same device |
| `message` | Template; `{device}`, `{device_id}`, `{values}`, `{rule}` and any metric name |
| `actions` | What to do on transition (see [Actions](#actions)) |

## Expression language

Expressions are parsed with `ast` and executed by an interpreter with a fixed
node whitelist. `eval` is never called. Attribute access, subscripting,
comprehensions, lambdas, assignment, imports and calls to anything outside the
catalogue are rejected — at *save* time, so a malformed rule cannot reach
production.

### Values

* A bare identifier is a metric: `temp`, `co2`, `power_kw`.
* `online` is device liveness, derived from `last_seen` and
  `AETHER_OFFLINE_AFTER_SECONDS`.
* Numbers and `true` / `false` behave as expected.

### Operators

`and` `or` `not` · `< <= > >= == !=` (chainable: `10 < temp < 30`) ·
`+ - * / % **` · `x if cond else y`

### Functions

| Signature | Meaning |
| --------- | ------- |
| `avg(metric, seconds)` | Mean over a trailing window |
| `min(metric, seconds)` | Minimum over a trailing window |
| `max(metric, seconds)` | Maximum over a trailing window |
| `count(metric, seconds)` | Number of samples in the window |
| `delta(metric, seconds)` | Last value minus first value in the window |
| `age(metric)` | Seconds since the metric was last reported |
| `defined(metric)` | True when the metric has a current value |
| `abs` `round` `floor` `ceil` `sqrt` `clamp` | Scalar helpers |

Window functions read the `telemetry` table directly, so they see full history,
not just the latest frame.

### Missing data

A metric with no value evaluates to "no value", and **an ordering comparison
against no value is always false**. This matters:

```python
temp < 5      # does NOT fire on a device that has never reported temp
```

Without that rule, every freezer alarm would fire for every unrelated device on
the site. Use `defined(temp) and temp < 5` when you want to be explicit, and
`not online` when absence itself is the problem.

Division by zero yields no value rather than raising.

### Examples

```python
temp > 30 and humidity > 70                       # compound threshold
avg(co2, 300) > 1200                              # sustained air quality
delta(pressure, 900) < -3                         # rapid barometric drop
not online                                        # device stopped reporting
count(temp, 600) < 5                              # reporting too slowly
abs(vibration - 0.5) > 0.25 and age(vibration) < 60
power_kw > 80 or current_a > 120                  # either limit breached
(temp if online else 0) > 40                      # ignore stale readings
```

## Lifecycle

```
        condition true            held >= for_seconds          condition false
idle ─────────────────▶ pending ──────────────────────▶ firing ────────────────▶ resolved
  ▲                        │                              │
  └────────────────────────┘  condition false             │  cooldown blocks the
        (timer resets)                                    │  next firing until it
                                                          ▼  expires
```

* **Debounce** — `for_seconds` requires the condition to hold *continuously*.
  Any evaluation where it is false resets the timer, so a single noisy sample
  cannot trip a 60-second rule.
* **Cooldown** — after an alert fires, the same `(rule, device)` pair will not
  fire again until `cooldown_seconds` has elapsed since the last firing, even if
  the condition clears and returns. Resolution is never suppressed.
* **One open alert per pair** — while an alert is open, further true
  evaluations are no-ops.
* **Restart safety** — on startup the engine reloads open alerts, so an alert
  that fired before a restart can still resolve normally.

## When rules are evaluated

Two triggers:

1. **On arrival** — every frame evaluates the rules targeting its device,
   throttled to one pass per device per `AETHER_RULE_MIN_INTERVAL` seconds
   (default 0.5) so a bursting device cannot spin the CPU.
2. **On a sweep** — every `AETHER_RULE_SWEEP_SECONDS` (default 30) every device
   is re-evaluated.

The sweep is not an optimisation, it is what makes rules about *absence* work.
A rule like `not online` or `age(temp) > 600` can never be triggered by an
arriving frame, because the device that should fire it is exactly the one that
has stopped sending. It also lets window-based alerts resolve once their window
has moved past the excursion. Setting `AETHER_RULE_SWEEP_SECONDS=0` disables it,
at the cost of those rule shapes.

`POST /api/rules/evaluate` runs a sweep on demand; the dashboard's **Run rules**
button calls it.

## Actions

Actions run on a small thread pool. A failure is logged and recorded in
`GET /api/alerts/actions/history`; it never blocks ingest or aborts the alert.

```jsonc
[
  {"type": "log", "level": "error"},

  {"type": "mqtt",
   "topic": "aether/dev/{device_id}/cmd",     // {device_id} {rule_id} {severity}
   "payload": {"alarm": true},
   "retain": false},

  {"type": "webhook",
   "url": "https://hooks.example.com/aether",
   "headers": {"Authorization": "Bearer …"}},

  {"type": "log", "when": "resolved"}          // "fired" (default) | "resolved" | "any"
]
```

Webhooks receive `{"event": "fired"|"resolved", "alert": {…}}` and time out
after `AETHER_WEBHOOK_TIMEOUT` seconds.

## Starter rules

`python -m aether.cli seed` installs six rules that match the simulated fleet —
high CO₂, cold-chain excursion, bearing vibration, mains overload, silent
device, and pressure collapse. Read them as worked examples:

```bash
python -m aether.cli rules export my-rules.json
```

Editing that file and re-importing is the fastest way to move a ruleset between
environments.

## Testing a rule

1. Select the device in the dashboard.
2. Open the **Rules** tab → **New rule**, type an expression, press **Preview**.
   You get the exact metric snapshot and whether it matches, without saving.
3. Save, then press **Run rules** in the left panel to force an immediate
   evaluation pass rather than waiting for the next frame.

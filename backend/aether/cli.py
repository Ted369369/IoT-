"""Command line entry point.

    python -m aether.cli serve            # API + dashboard on :8000
    python -m aether.cli simulate --direct --duration 60
    python -m aether.cli seed             # starter rules + demo history
    python -m aether.cli doctor           # check config, broker, twin model
    python -m aether.cli rules export rules.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .config import get_settings
from .models import Rule
from .storage.repositories import new_id

log = logging.getLogger("aether.cli")

STARTER_RULES: List[Dict[str, Any]] = [
    {
        "name": "High CO2",
        "expression": "avg(co2, 120) > 1200",
        "target": "ESP-CLIMATE-*",
        "severity": "warning",
        "for_seconds": 30,
        "cooldown_seconds": 300,
        "message": "CO2 at {device} is {co2} ppm -- ventilate the area",
        "actions": [{"type": "log", "level": "warning"}],
    },
    {
        "name": "Cold chain excursion",
        "expression": "temp > 8 and age(temp) < 120",
        "target": "ESP-COLDROOM-*",
        "severity": "critical",
        "for_seconds": 60,
        "cooldown_seconds": 600,
        "message": "Cold room {device} is at {temp}C (limit 8C)",
        "actions": [
            {"type": "log", "level": "error"},
            {"type": "mqtt", "topic": "aether/dev/{device_id}/cmd", "payload": {"alarm": True}},
        ],
    },
    {
        "name": "Bearing vibration",
        "expression": "avg(vibration, 60) > 1.2",
        "target": "PLC-*",
        "severity": "critical",
        "for_seconds": 20,
        "cooldown_seconds": 900,
        "message": "{device} is vibrating at {vibration} mm/s -- inspect the bearings",
        "actions": [{"type": "log", "level": "error"}],
    },
    {
        "name": "Mains overload",
        "expression": "power_kw > 80 or current_a > 120",
        "target": "MTR-*",
        "severity": "critical",
        "for_seconds": 15,
        "cooldown_seconds": 300,
        "message": "Switchgear load {values} above contracted capacity",
        "actions": [{"type": "log", "level": "error"}],
    },
    {
        "name": "Device gone quiet",
        "expression": "not online",
        "target": "*",
        "severity": "warning",
        "for_seconds": 0,
        "cooldown_seconds": 1800,
        "message": "{device} has stopped reporting",
        "actions": [{"type": "log", "level": "warning"}],
    },
    {
        "name": "Pressure collapse",
        "expression": "delta(pressure, 900) < -3",
        "target": "ESP-CLIMATE-*",
        "severity": "info",
        "for_seconds": 0,
        "cooldown_seconds": 3600,
        "message": "Barometric pressure dropping fast at {device}",
        "actions": [{"type": "log", "level": "info"}],
    },
]


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _platform(start_mqtt: bool = False):
    from .api.platform import Platform

    return Platform(get_settings(), start_mqtt=start_mqtt)


# --- commands --------------------------------------------------------------

def cmd_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn
    except ImportError:
        print("uvicorn is not installed. Run: pip install -r requirements.txt", file=sys.stderr)
        return 1

    settings = get_settings()
    host = args.host or settings.api_host
    port = args.port or settings.api_port
    print("Aether {0} -- dashboard: http://{1}:{2}/".format(__version__, host, port))
    print("API docs: http://{0}:{1}/docs".format(host, port))
    uvicorn.run(
        "aether.api.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=args.reload,
        log_level="debug" if args.verbose else "info",
    )
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    from .simulator import Simulator, install_signal_handlers

    settings = get_settings()
    simulator = Simulator(settings, interval=args.interval)
    install_signal_handlers(simulator)

    if args.direct:
        platform = _platform(start_mqtt=False)
        print(
            "Simulating {0} devices straight into {1} (no broker or server needed)".format(
                len(simulator.fleet), settings.database_path
            )
        )
        try:
            emitted = simulator.run_direct(platform.ingest, duration=args.duration)
        finally:
            platform.shutdown()
    elif args.http:
        print(
            "Posting {0} devices to {1} (no broker needed; dashboard updates live)".format(
                len(simulator.fleet), args.api_url
            )
        )
        emitted = simulator.run_http(args.api_url, duration=args.duration)
    else:
        print(
            "Publishing {0} devices to mqtt://{1}:{2}".format(
                len(simulator.fleet), settings.mqtt.host, settings.mqtt.port
            )
        )
        emitted = simulator.run_mqtt(duration=args.duration)

    print("emitted {0} frames".format(emitted))
    return 0


def cmd_seed(args: argparse.Namespace) -> int:
    platform = _platform(start_mqtt=False)
    try:
        existing = {rule.name for rule in platform.rules.list()}
        created = 0
        for spec in STARTER_RULES:
            if spec["name"] in existing:
                continue
            platform.rules.save(Rule(rule_id=new_id("rul"), **spec))
            created += 1
        print("seeded {0} rule(s)".format(created))

        if args.history_minutes > 0:
            from .simulator import Simulator

            simulator = Simulator(platform.settings, interval=0.0)
            step_ms = 30_000
            steps = int(args.history_minutes * 60_000 / step_ms)
            now = int(time.time() * 1000)
            frames = 0
            for device in simulator.fleet:
                stored = platform.devices.ensure(device.device_id)
                stored.kind = device.kind
                stored.twin_node = device.twin_node
                stored.firmware = device.firmware
                platform.devices.upsert(stored)
                for step in range(steps):
                    elapsed = step * (step_ms / 1000.0)
                    frame = device.frame(elapsed)
                    frame.ts = now - (steps - step) * step_ms
                    platform.telemetry.insert(frame.readings())
                    frames += 1
                platform.devices.touch(device.device_id, now - step_ms)
            print("backfilled {0} frames of history".format(frames))
    finally:
        platform.shutdown()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = get_settings()
    print("aether {0}".format(__version__))
    print("  python        : {0}".format(sys.version.split()[0]))
    print("  database      : {0}".format(settings.database_path))
    print("  twin model    : {0}".format(settings.twin_model_path))
    print("  web root      : {0}".format(settings.web_root))
    print(
        "  mqtt          : {0}:{1} (tls={2})".format(
            settings.mqtt.host, settings.mqtt.port, settings.mqtt.tls
        )
    )

    problems = 0
    for module in ("fastapi", "uvicorn", "paho.mqtt.client", "pydantic"):
        try:
            __import__(module)
            print("  [ok]   {0}".format(module))
        except ImportError:
            print("  [MISS] {0}".format(module))
            problems += 1

    from .twin.scene import TwinValidationError, load_twin

    try:
        twin = load_twin(settings.twin_model_path)
        issues = twin.validate()
        print("  [ok]   twin model: {0} nodes, {1} zones".format(len(twin.nodes), len(twin.zones)))
        for issue in issues:
            print("         ! {0}".format(issue))
            problems += 1
    except TwinValidationError as exc:
        print("  [FAIL] twin model: {0}".format(exc))
        problems += 1

    platform = _platform(start_mqtt=False)
    try:
        devices = platform.devices.list()
        print("  [ok]   database: {0} devices, {1} telemetry rows".format(
            len(devices), platform.telemetry.count()
        ))
    finally:
        platform.shutdown()

    if args.check_broker:
        from .ingest.mqtt_client import MqttBridge

        bridge = MqttBridge(settings.mqtt)
        bridge.start(subscriptions=[])
        ok = bridge.wait_connected(args.broker_timeout)
        bridge.stop()
        print("  [{0}] broker reachable".format("ok" if ok else "FAIL"))
        problems += 0 if ok else 1

    print("{0} problem(s)".format(problems))
    return 0 if problems == 0 else 2


def cmd_ingest(args: argparse.Namespace) -> int:
    """Run ingest headlessly -- useful when the API lives on another host."""

    platform = _platform(start_mqtt=True)
    print("ingest running against mqtt://{0}:{1}; Ctrl-C to stop".format(
        platform.settings.mqtt.host, platform.settings.mqtt.port
    ))
    try:
        while True:
            time.sleep(5)
            stats = platform.ingest.stats
            log.info(
                "frames=%s readings=%s alerts=%s errors=%s",
                stats["frames"], stats["readings"], stats["alerts_fired"], stats["decode_errors"],
            )
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        platform.shutdown()
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    platform = _platform(start_mqtt=False)
    try:
        if args.action == "export":
            payload = [rule.to_dict() for rule in platform.rules.list()]
            Path(args.path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print("exported {0} rule(s) to {1}".format(len(payload), args.path))
        else:
            raw = json.loads(Path(args.path).read_text(encoding="utf-8"))
            imported = 0
            for spec in raw:
                spec.pop("rule_id", None)
                spec.pop("created_at", None)
                spec.pop("updated_at", None)
                platform.rules.save(Rule(rule_id=new_id("rul"), **spec))
                imported += 1
            print("imported {0} rule(s)".format(imported))
    finally:
        platform.shutdown()
    return 0


# --- argument parsing ------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aether", description="Aether IoT digital-twin platform")
    parser.add_argument("--verbose", "-v", action="store_true", help="debug logging")
    parser.add_argument("--version", action="version", version="aether {0}".format(__version__))
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the API and dashboard")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.add_argument("--reload", action="store_true", help="auto-reload on source changes")
    serve.set_defaults(func=cmd_serve)

    simulate = sub.add_parser("simulate", help="emit synthetic telemetry")
    transport = simulate.add_mutually_exclusive_group()
    transport.add_argument(
        "--http",
        action="store_true",
        help="POST to a running API instead of MQTT (dashboard updates live)",
    )
    transport.add_argument(
        "--direct",
        action="store_true",
        help="write straight to storage; needs neither broker nor server",
    )
    simulate.add_argument(
        "--api-url", default="http://127.0.0.1:8000", help="API base URL for --http"
    )
    simulate.add_argument("--interval", type=float, default=2.0, help="seconds between rounds")
    simulate.add_argument("--duration", type=float, default=None, help="stop after N seconds")
    simulate.set_defaults(func=cmd_simulate)

    seed = sub.add_parser("seed", help="install starter rules and demo history")
    seed.add_argument("--history-minutes", type=int, default=120)
    seed.set_defaults(func=cmd_seed)

    doctor = sub.add_parser("doctor", help="verify the installation")
    doctor.add_argument("--check-broker", action="store_true")
    doctor.add_argument("--broker-timeout", type=float, default=5.0)
    doctor.set_defaults(func=cmd_doctor)

    ingest = sub.add_parser("ingest", help="run MQTT ingest without the API")
    ingest.set_defaults(func=cmd_ingest)

    rules = sub.add_parser("rules", help="import/export rules as JSON")
    rules.add_argument("action", choices=["export", "import"])
    rules.add_argument("path")
    rules.set_defaults(func=cmd_rules)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

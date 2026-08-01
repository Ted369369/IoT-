"""A synthetic device fleet.

The simulator makes the platform demonstrable without hardware.  It can run in
three modes:

``mqtt``   publish JSON frames to the broker exactly as firmware would, which
           exercises the full ingest path.
``http``   POST frames to a running API.  No broker needed, and because the
           frames enter through the server's own ingest service the dashboard
           updates live -- this is what the quickstart uses.
``direct`` open the database in-process and write to it.  Needs neither broker
           nor server, which is what CI and offline backfills use; a separately
           running dashboard will not see these frames until it refreshes.

Each device follows a profile with a diurnal baseline, correlated noise and an
optional fault schedule so alert rules have something to fire on.
"""

from __future__ import annotations

import json
import logging
import math
import random
import signal
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .config import Settings, get_settings
from .models import Frame, now_ms

log = logging.getLogger("aether.simulator")


@dataclass
class MetricProfile:
    """How one metric behaves over time."""

    name: str
    baseline: float
    amplitude: float = 0.0       # diurnal swing, peak-to-baseline
    noise: float = 0.0           # per-sample gaussian sigma
    drift: float = 0.0           # units per hour of slow drift
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    digits: int = 2

    def sample(self, elapsed_s: float, phase: float) -> float:
        day_fraction = ((elapsed_s / 86400.0) + phase) % 1.0
        value = self.baseline
        value += self.amplitude * math.sin(2 * math.pi * day_fraction)
        value += self.drift * (elapsed_s / 3600.0)
        if self.noise:
            value += random.gauss(0.0, self.noise)
        if self.minimum is not None:
            value = max(self.minimum, value)
        if self.maximum is not None:
            value = min(self.maximum, value)
        return round(value, self.digits)


@dataclass
class Fault:
    """A scheduled excursion that pushes one metric out of range."""

    metric: str
    starts_at_s: float
    duration_s: float
    offset: float

    def active(self, elapsed_s: float) -> bool:
        return self.starts_at_s <= elapsed_s < self.starts_at_s + self.duration_s


@dataclass
class SimulatedDevice:
    device_id: str
    twin_node: str = ""
    kind: str = "sensor"
    metrics: List[MetricProfile] = field(default_factory=list)
    faults: List[Fault] = field(default_factory=list)
    phase: float = field(default_factory=lambda: random.random())
    firmware: str = "sim-1.4.0"

    def frame(self, elapsed_s: float) -> Frame:
        values: Dict[str, float] = {}
        for profile in self.metrics:
            value = profile.sample(elapsed_s, self.phase)
            for fault in self.faults:
                if fault.metric == profile.name and fault.active(elapsed_s):
                    value = round(value + fault.offset, profile.digits)
            values[profile.name] = value
        values["rssi"] = float(random.randint(-82, -48))
        return Frame(
            device_id=self.device_id,
            ts=now_ms(),
            metrics=values,
            quality=100,
            meta={"fw": self.firmware, "sim": True},
        )


# --- fleet presets ---------------------------------------------------------

def _climate(device_id: str, node: str, temp_base: float, co2_base: float) -> SimulatedDevice:
    return SimulatedDevice(
        device_id=device_id,
        twin_node=node,
        kind="climate",
        metrics=[
            MetricProfile("temp", temp_base, amplitude=2.5, noise=0.12, minimum=-10, maximum=60),
            MetricProfile("humidity", 48.0, amplitude=6.0, noise=0.6, minimum=5, maximum=99),
            MetricProfile("co2", co2_base, amplitude=180.0, noise=14.0, minimum=380, maximum=5000, digits=0),
            MetricProfile("pressure", 1013.0, amplitude=1.2, noise=0.08, digits=2),
        ],
    )


def _machine(device_id: str, node: str, power_base: float) -> SimulatedDevice:
    return SimulatedDevice(
        device_id=device_id,
        twin_node=node,
        kind="machine",
        metrics=[
            MetricProfile("temp", 41.0, amplitude=3.0, noise=0.3, minimum=10, maximum=120),
            MetricProfile("vibration", 0.42, amplitude=0.05, noise=0.03, minimum=0, maximum=6, digits=3),
            MetricProfile("power_kw", power_base, amplitude=power_base * 0.25, noise=0.4, minimum=0),
            MetricProfile("rpm", 1480.0, amplitude=40.0, noise=9.0, minimum=0, digits=0),
        ],
    )


def default_fleet() -> List[SimulatedDevice]:
    """Eight devices that line up with the shipped twin model."""

    fleet = [
        _climate("ESP-CLIMATE-01", "N-CLIMATE-A", 22.5, 620),
        _climate("ESP-CLIMATE-02", "N-CLIMATE-B", 23.8, 780),
        _climate("ESP-CLIMATE-03", "N-OFFICE-A", 24.6, 900),
        _machine("PLC-PRESS-01", "N-PRESS-01", 11.5),
        _machine("PLC-PRESS-02", "N-PRESS-02", 12.8),
        _machine("PLC-CNC-01", "N-CNC-01", 8.2),
        SimulatedDevice(
            device_id="ESP-COLDROOM-01",
            twin_node="N-COLDROOM",
            kind="coldchain",
            metrics=[
                MetricProfile("temp", 3.2, amplitude=0.6, noise=0.09, minimum=-25, maximum=25),
                MetricProfile("humidity", 78.0, amplitude=3.0, noise=0.7, minimum=10, maximum=99),
                MetricProfile("door_open", 0.0, noise=0.0, minimum=0, maximum=1, digits=0),
            ],
        ),
        SimulatedDevice(
            device_id="MTR-MAINS-01",
            twin_node="N-SWITCHGEAR",
            kind="energy",
            metrics=[
                MetricProfile("power_kw", 46.0, amplitude=14.0, noise=1.1, minimum=0),
                MetricProfile("voltage", 231.0, amplitude=2.0, noise=0.5, minimum=180, maximum=270),
                MetricProfile("current_a", 68.0, amplitude=18.0, noise=1.4, minimum=0),
                MetricProfile("pf", 0.94, amplitude=0.02, noise=0.006, minimum=0, maximum=1, digits=3),
            ],
        ),
    ]

    # Excursions the shipped starter rules will catch.  Each is scheduled so
    # that -- allowing for the rule's window and its for_seconds debounce -- it
    # fires within the first three minutes of a demo, and stays out of range
    # long enough afterwards to show the alert resolving.
    #
    #   power   fires ~75s   (power_kw > 80, debounce 15s)
    #   vibration ~100s      (avg over 60s > 1.2, debounce 20s)
    #   cold chain ~100s     (temp > 8, debounce 60s)
    #   CO2     ~120s        (avg over 120s > 1200, debounce 30s)
    # Offsets clear each threshold across the whole diurnal swing -- device
    # phase is randomised, so an offset that only crosses at the peak would
    # make the demo fire or not depending on the run.
    fleet[7].faults.append(Fault("power_kw", starts_at_s=55, duration_s=240, offset=60.0))
    fleet[3].faults.append(Fault("vibration", starts_at_s=45, duration_s=300, offset=1.4))
    fleet[6].faults.append(Fault("temp", starts_at_s=35, duration_s=300, offset=6.5))
    fleet[0].faults.append(Fault("co2", starts_at_s=30, duration_s=420, offset=1400.0))
    return fleet


# --- runner ----------------------------------------------------------------

class Simulator:
    def __init__(
        self,
        settings: Optional[Settings] = None,
        fleet: Optional[List[SimulatedDevice]] = None,
        interval: float = 2.0,
    ):
        self.settings = settings or get_settings()
        self.fleet = fleet if fleet is not None else default_fleet()
        self.interval = max(0.05, interval)
        self._running = False

    def stop(self) -> None:
        self._running = False

    def run(self, sink: Callable[[SimulatedDevice, Frame], None], duration: Optional[float] = None) -> int:
        """Emit frames until ``duration`` seconds elapse (or forever if ``None``)."""

        self._running = True
        started = time.time()
        emitted = 0
        while self._running:
            elapsed = time.time() - started
            if duration is not None and elapsed >= duration:
                break
            for device in self.fleet:
                sink(device, device.frame(elapsed))
                emitted += 1
            time.sleep(self.interval)
        return emitted

    # -- sinks --------------------------------------------------------------

    def run_direct(self, ingest, duration: Optional[float] = None, register: bool = True) -> int:
        if register:
            for device in self.fleet:
                stored = ingest.devices.ensure(device.device_id)
                stored.name = device.device_id
                stored.kind = device.kind
                stored.firmware = device.firmware
                stored.twin_node = device.twin_node
                ingest.devices.upsert(stored)

        def sink(_device: SimulatedDevice, frame: Frame) -> None:
            ingest.ingest_frame(frame)

        return self.run(sink, duration)

    def run_http(self, base_url: str, duration: Optional[float] = None) -> int:
        """POST one batch per round to a running API.

        Frames take the server's normal ingest path, so rules fire and every
        connected dashboard updates live.
        """

        endpoint = base_url.rstrip("/") + "/api/telemetry/batch"
        self._register_over_http(base_url)

        pending: List[Dict[str, object]] = []

        def sink(_device: SimulatedDevice, frame: Frame) -> None:
            pending.append(frame.to_dict())

        def flush() -> None:
            if not pending:
                return
            body = json.dumps(pending).encode("utf-8")
            del pending[:]
            request = urllib.request.Request(
                endpoint, data=body, method="POST", headers={"Content-Type": "application/json"}
            )
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    response.read(2048)
            except urllib.error.URLError as exc:
                log.warning("uplink to %s failed: %s", endpoint, exc)

        # Wrap the sink so each round posts exactly one batch.
        def batched(device: SimulatedDevice, frame: Frame) -> None:
            sink(device, frame)
            if len(pending) >= len(self.fleet):
                flush()

        try:
            return self.run(batched, duration)
        finally:
            flush()

    def _register_over_http(self, base_url: str) -> None:
        """Pre-create devices so twin bindings exist before the first frame."""

        for device in self.fleet:
            payload = json.dumps(
                {
                    "device_id": device.device_id,
                    "name": device.device_id,
                    "kind": device.kind,
                    "firmware": device.firmware,
                    "twin_node": device.twin_node,
                }
            ).encode("utf-8")
            request = urllib.request.Request(
                base_url.rstrip("/") + "/api/devices",
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    response.read(1024)
            except urllib.error.HTTPError as exc:
                if exc.code != 409:  # 409 just means it already exists
                    log.warning("could not register %s: %s", device.device_id, exc)
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    "cannot reach the API at {0}: {1}".format(base_url, exc)
                ) from exc

    def run_mqtt(self, duration: Optional[float] = None) -> int:
        from .ingest.mqtt_client import MqttBridge, MqttUnavailable

        bridge = MqttBridge(self.settings.mqtt)
        bridge.settings.client_id = "aether-simulator"
        bridge.start(subscriptions=[])
        if not bridge.wait_connected(10.0):
            raise MqttUnavailable(
                "could not reach broker at {0}:{1} ({2})".format(
                    self.settings.mqtt.host, self.settings.mqtt.port, bridge.last_error or "timeout"
                )
            )

        for device in self.fleet:
            bridge.publish(
                self.settings.mqtt.topic("dev", device.device_id, "status"),
                json.dumps({"online": True, "fw": device.firmware, "kind": device.kind}),
                retain=True,
            )

        def sink(device: SimulatedDevice, frame: Frame) -> None:
            bridge.publish(
                self.settings.mqtt.topic("dev", device.device_id, "telemetry"),
                json.dumps({"ts": frame.ts, "metrics": frame.metrics, "fw": device.firmware}),
            )

        try:
            return self.run(sink, duration)
        finally:
            bridge.stop()


def install_signal_handlers(simulator: Simulator) -> None:  # pragma: no cover - interactive
    def _handle(signum, frame):
        log.info("stopping simulator")
        simulator.stop()

    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", signal.SIGINT)):
        try:
            signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass

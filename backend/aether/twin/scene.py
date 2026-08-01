"""Loading and validation for ``web/data/twin_model.json``.

The same file is the single source of truth for both ends of the system: the
browser builds the 3D scene from it, and the backend uses it to resolve which
node a device is mounted on and which zone an alert belongs to.

Coordinates are metres.  ``x`` runs west->east, ``z`` runs north->south (the
Three.js ground plane), and ``y`` is height above the floor's elevation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..models import Device


class TwinValidationError(ValueError):
    """Raised when the twin model is structurally unusable."""


@dataclass
class Floor:
    id: str
    name: str
    elevation: float = 0.0
    height: float = 4.0

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "elevation": self.elevation, "height": self.height}


@dataclass
class Zone:
    id: str
    name: str
    floor: str
    rect: Tuple[float, float, float, float]  # x, z, width, depth
    color: str = "#3f7fb8"
    kind: str = "area"

    def contains(self, x: float, z: float) -> bool:
        px, pz, w, d = self.rect
        return px <= x <= px + w and pz <= z <= pz + d

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "floor": self.floor,
            "rect": list(self.rect),
            "color": self.color,
            "kind": self.kind,
        }


@dataclass
class Node:
    """A physical mounting point that a device can be bound to."""

    id: str
    name: str
    floor: str
    position: Tuple[float, float, float]
    kind: str = "sensor"
    metrics: List[str] = field(default_factory=list)
    zone: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "floor": self.floor,
            "position": list(self.position),
            "kind": self.kind,
            "metrics": self.metrics,
            "zone": self.zone,
        }


@dataclass
class Asset:
    """Static geometry -- machines, racks, walls -- drawn as boxes."""

    id: str
    name: str
    floor: str
    position: Tuple[float, float, float]
    size: Tuple[float, float, float]
    color: str = "#5a6472"
    rotation: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "floor": self.floor,
            "position": list(self.position),
            "size": list(self.size),
            "color": self.color,
            "rotation": self.rotation,
        }


def _as_tuple(value: Any, length: int, label: str) -> Tuple[float, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != length:
        raise TwinValidationError("{0} must be a list of {1} numbers".format(label, length))
    try:
        return tuple(float(v) for v in value)
    except (TypeError, ValueError) as exc:
        raise TwinValidationError("{0} must contain numbers".format(label)) from exc


@dataclass
class TwinModel:
    site_name: str
    units: str
    size: Tuple[float, float]
    floors: List[Floor]
    zones: List[Zone]
    nodes: List[Node]
    assets: List[Asset]
    source_path: Optional[Path] = None
    raw: Dict[str, Any] = field(default_factory=dict)

    # -- lookups ------------------------------------------------------------

    def node(self, node_id: str) -> Optional[Node]:
        return next((n for n in self.nodes if n.id == node_id), None)

    def floor(self, floor_id: str) -> Optional[Floor]:
        return next((f for f in self.floors if f.id == floor_id), None)

    def zone(self, zone_id: str) -> Optional[Zone]:
        return next((z for z in self.zones if z.id == zone_id), None)

    def zone_at(self, floor_id: str, x: float, z: float) -> Optional[Zone]:
        for zone in self.zones:
            if zone.floor == floor_id and zone.contains(x, z):
                return zone
        return None

    def resolve_node_zone(self, node: Node) -> Optional[Zone]:
        if node.zone:
            return self.zone(node.zone)
        return self.zone_at(node.floor, node.position[0], node.position[2])

    # -- device binding -----------------------------------------------------

    def bind(self, devices: Iterable[Device], offline_after_seconds: int = 90) -> List[Dict[str, Any]]:
        """Attach live device records to their twin nodes for the dashboard."""

        by_node: Dict[str, List[Device]] = {}
        unplaced: List[Device] = []
        for device in devices:
            if device.twin_node and self.node(device.twin_node) is not None:
                by_node.setdefault(device.twin_node, []).append(device)
            else:
                unplaced.append(device)

        placements: List[Dict[str, Any]] = []
        for node in self.nodes:
            zone = self.resolve_node_zone(node)
            floor = self.floor(node.floor)
            placements.append(
                {
                    "node": node.to_dict(),
                    "zone_name": zone.name if zone else "",
                    "elevation": floor.elevation if floor else 0.0,
                    "devices": [d.to_dict(offline_after_seconds) for d in by_node.get(node.id, [])],
                }
            )
        if unplaced:
            placements.append(
                {
                    "node": None,
                    "zone_name": "",
                    "elevation": 0.0,
                    "devices": [d.to_dict(offline_after_seconds) for d in unplaced],
                }
            )
        return placements

    # -- serialisation ------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "site": {"name": self.site_name, "units": self.units, "size": list(self.size)},
            "floors": [f.to_dict() for f in self.floors],
            "zones": [z.to_dict() for z in self.zones],
            "nodes": [n.to_dict() for n in self.nodes],
            "assets": [a.to_dict() for a in self.assets],
        }

    def validate(self) -> List[str]:
        """Return non-fatal problems: dangling references, duplicates, strays."""

        issues: List[str] = []
        floor_ids = {f.id for f in self.floors}
        zone_ids = {z.id for z in self.zones}

        for collection, label in ((self.floors, "floor"), (self.zones, "zone"), (self.nodes, "node")):
            seen = set()
            for item in collection:
                if item.id in seen:
                    issues.append("duplicate {0} id: {1}".format(label, item.id))
                seen.add(item.id)

        for zone in self.zones:
            if zone.floor not in floor_ids:
                issues.append("zone {0} references unknown floor {1}".format(zone.id, zone.floor))
        for node in self.nodes:
            if node.floor not in floor_ids:
                issues.append("node {0} references unknown floor {1}".format(node.id, node.floor))
            if node.zone and node.zone not in zone_ids:
                issues.append("node {0} references unknown zone {1}".format(node.id, node.zone))
            width, depth = self.size
            if not (0 <= node.position[0] <= width and 0 <= node.position[2] <= depth):
                issues.append("node {0} sits outside the site footprint".format(node.id))
        for asset in self.assets:
            if asset.floor not in floor_ids:
                issues.append("asset {0} references unknown floor {1}".format(asset.id, asset.floor))
        return issues


def load_twin(path: Path) -> TwinModel:
    """Parse a twin model file, raising :class:`TwinValidationError` on bad input."""

    path = Path(path)
    if not path.is_file():
        raise TwinValidationError("twin model not found: {0}".format(path))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise TwinValidationError("twin model is not valid JSON: {0}".format(exc)) from exc
    if not isinstance(raw, dict):
        raise TwinValidationError("twin model must be a JSON object")

    site = raw.get("site") or {}
    size = _as_tuple(site.get("size", [50, 30]), 2, "site.size")

    floors = [
        Floor(
            id=str(item["id"]),
            name=str(item.get("name", item["id"])),
            elevation=float(item.get("elevation", 0.0)),
            height=float(item.get("height", 4.0)),
        )
        for item in raw.get("floors", [])
        if isinstance(item, dict) and "id" in item
    ]
    if not floors:
        floors = [Floor(id="F1", name="Ground floor")]

    zones = [
        Zone(
            id=str(item["id"]),
            name=str(item.get("name", item["id"])),
            floor=str(item.get("floor", floors[0].id)),
            rect=_as_tuple(item.get("rect", [0, 0, 1, 1]), 4, "zone.rect"),  # type: ignore[arg-type]
            color=str(item.get("color", "#3f7fb8")),
            kind=str(item.get("kind", "area")),
        )
        for item in raw.get("zones", [])
        if isinstance(item, dict) and "id" in item
    ]

    nodes = [
        Node(
            id=str(item["id"]),
            name=str(item.get("name", item["id"])),
            floor=str(item.get("floor", floors[0].id)),
            position=_as_tuple(item.get("position", [0, 0, 0]), 3, "node.position"),  # type: ignore[arg-type]
            kind=str(item.get("kind", "sensor")),
            metrics=[str(m) for m in item.get("metrics", [])],
            zone=str(item.get("zone", "")),
        )
        for item in raw.get("nodes", [])
        if isinstance(item, dict) and "id" in item
    ]

    assets = [
        Asset(
            id=str(item["id"]),
            name=str(item.get("name", item["id"])),
            floor=str(item.get("floor", floors[0].id)),
            position=_as_tuple(item.get("position", [0, 0, 0]), 3, "asset.position"),  # type: ignore[arg-type]
            size=_as_tuple(item.get("size", [1, 1, 1]), 3, "asset.size"),  # type: ignore[arg-type]
            color=str(item.get("color", "#5a6472")),
            rotation=float(item.get("rotation", 0.0)),
        )
        for item in raw.get("assets", [])
        if isinstance(item, dict) and "id" in item
    ]

    return TwinModel(
        site_name=str(site.get("name", "Untitled site")),
        units=str(site.get("units", "meters")),
        size=(size[0], size[1]),
        floors=floors,
        zones=zones,
        nodes=nodes,
        assets=assets,
        source_path=path,
        raw=raw,
    )

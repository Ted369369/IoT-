"""Twin model parsing, validation and device binding."""

from __future__ import annotations

import json

import pytest

from aether.models import Device
from aether.twin.scene import TwinValidationError, load_twin


class TestLoading:
    def test_loads_the_fixture(self, twin_path):
        twin = load_twin(twin_path)
        assert twin.site_name == "Test site"
        assert twin.size == (40.0, 30.0)
        assert len(twin.floors) == 2
        assert len(twin.nodes) == 2

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(TwinValidationError):
            load_twin(tmp_path / "nope.json")

    def test_malformed_json_raises(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(TwinValidationError):
            load_twin(path)

    def test_bad_geometry_raises(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text(
            json.dumps(
                {
                    "site": {"size": [10, 10]},
                    "floors": [{"id": "F1"}],
                    "nodes": [{"id": "N", "floor": "F1", "position": [1, 2]}],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(TwinValidationError):
            load_twin(path)

    def test_an_empty_model_still_gets_a_default_floor(self, tmp_path):
        path = tmp_path / "min.json"
        path.write_text(json.dumps({"site": {"name": "Bare"}}), encoding="utf-8")
        twin = load_twin(path)
        assert [floor.id for floor in twin.floors] == ["F1"]


class TestValidation:
    def test_a_good_model_has_no_issues(self, twin_path):
        assert load_twin(twin_path).validate() == []

    def test_dangling_floor_reference_is_reported(self, tmp_path):
        path = tmp_path / "twin.json"
        path.write_text(
            json.dumps(
                {
                    "site": {"size": [20, 20]},
                    "floors": [{"id": "F1"}],
                    "nodes": [{"id": "N", "floor": "F9", "position": [1, 1, 1]}],
                }
            ),
            encoding="utf-8",
        )
        issues = load_twin(path).validate()
        assert any("unknown floor" in issue for issue in issues)

    def test_node_outside_the_footprint_is_reported(self, tmp_path):
        path = tmp_path / "twin.json"
        path.write_text(
            json.dumps(
                {
                    "site": {"size": [10, 10]},
                    "floors": [{"id": "F1"}],
                    "nodes": [{"id": "N", "floor": "F1", "position": [99, 1, 1]}],
                }
            ),
            encoding="utf-8",
        )
        assert any("footprint" in issue for issue in load_twin(path).validate())


class TestGeometry:
    def test_zone_lookup_by_point(self, twin_path):
        twin = load_twin(twin_path)
        assert twin.zone_at("F1", 10, 8).id == "Z-A"
        assert twin.zone_at("F1", 39, 29) is None

    def test_explicit_zone_wins_over_geometry(self, twin_path):
        twin = load_twin(twin_path)
        node = twin.node("N-2")
        assert twin.resolve_node_zone(node).id == "Z-B"


class TestBinding:
    def test_devices_attach_to_their_nodes(self, twin_path):
        twin = load_twin(twin_path)
        placements = twin.bind([Device(device_id="D1", twin_node="N-1")])
        by_node = {p["node"]["id"]: p for p in placements if p["node"]}
        assert [d["device_id"] for d in by_node["N-1"]["devices"]] == ["D1"]
        assert by_node["N-2"]["devices"] == []

    def test_unplaced_devices_land_in_a_catch_all_bucket(self, twin_path):
        twin = load_twin(twin_path)
        placements = twin.bind([Device(device_id="D1", twin_node="")])
        catch_all = [p for p in placements if p["node"] is None]
        assert len(catch_all) == 1
        assert catch_all[0]["devices"][0]["device_id"] == "D1"

    def test_a_stale_node_reference_is_treated_as_unplaced(self, twin_path):
        twin = load_twin(twin_path)
        placements = twin.bind([Device(device_id="D1", twin_node="N-GONE")])
        assert any(p["node"] is None and p["devices"] for p in placements)

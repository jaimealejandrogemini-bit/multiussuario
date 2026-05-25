"""Tests for network topology graph module (topology.py)."""

from __future__ import annotations

import transaction
from ZODB.Connection import Connection

from src.db import open_connection, with_retry
from src.models import Device, Link
from src.topology import (
    find_all_paths,
    find_critical_links,
    find_impacted_devices,
    find_path,
    get_graph_data,
    seed_topology_from_inventory,
)


def _seed_topology(conn: Connection) -> None:
    """Seed a known topology: dev-001 connected to dev-002 and dev-003,
    dev-002 connected to dev-004, forming a tree with a redundant path
    dev-001→dev-003→dev-004.
    """
    root = conn.root()
    links_data = [
        ("link-1", "dev-001", "dev-002", "fiber", 2.5),
        ("link-2", "dev-002", "dev-004", "fiber", 120.0),
        ("link-3", "dev-001", "dev-003", "fiber", 45.0),
        ("link-4", "dev-003", "dev-004", "fiber", 85.0),
        ("link-5", "dev-001", "dev-005", "fiber", 0.5),
    ]
    for lid, src, tgt, ltype, dist in links_data:
        root["links"][lid] = Link(lid, src, tgt, ltype, dist)

    devices = [
        ("dev-001", "Router Principal", "router", "cliente1"),
        ("dev-002", "Switch Planta Baja", "switch", "cliente1"),
        ("dev-003", "Router Sucursal", "router", "cliente2"),
        ("dev-004", "Enlace Fibra", "link", "cliente2"),
        ("dev-005", "Servidor DC", "server", "cliente1"),
    ]
    for did, name, dtype, owner in devices:
        dev = Device(did, name, dtype, "localhost", 18000 + int(did[-1]), owner)
        root["devices"][did] = dev
    transaction.commit()


def test_find_path_direct(memory_db):
    """Shortest path between directly connected devices."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    path = find_path("dev-001", "dev-002")
    assert path == ["dev-001", "dev-002"]


def test_find_path_multi_hop(memory_db):
    """Shortest path between devices not directly connected."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    path = find_path("dev-001", "dev-004")
    # dev-001 → dev-002 → dev-004 is shorter than dev-001 → dev-003 → dev-004
    assert path == ["dev-001", "dev-002", "dev-004"]


def test_find_path_nonexistent_node(memory_db):
    """Non-existent device returns None."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    path = find_path("dev-001", "dev-999")
    assert path is None


def test_find_path_no_route(memory_db):
    """Isolated device returns None."""
    conn = open_connection()
    _seed_topology(conn)
    root = conn.root()
    root["devices"]["dev-999"] = Device(
        "dev-999", "Isolated", "router", "localhost", 18999, "cliente1"
    )
    transaction.commit()
    conn.close()

    path = find_path("dev-001", "dev-999")
    assert path is None


def test_find_all_paths_redundancy(memory_db):
    """Test that redundant paths are found in a meshed topology."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    paths = find_all_paths("dev-001", "dev-004", max_paths=5)
    # Two possible routes: via dev-002 or via dev-003
    assert len(paths) >= 2
    route_ids = {tuple(p) for p in paths}
    assert ("dev-001", "dev-002", "dev-004") in route_ids
    assert ("dev-001", "dev-003", "dev-004") in route_ids


def test_find_impacted_devices_no_impact(memory_db):
    """Leaf device failure should not impact others."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    impacted = find_impacted_devices("dev-005")
    assert impacted == []


def test_find_impacted_devices_cascade(memory_db):
    """Core router failure should isolate downstream devices."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    # Since the topology is connected, removing dev-001 should isolate dev-005
    impacted = find_impacted_devices("dev-001")
    impacted_ids = [d["id"] for d in impacted]
    # dev-005 is only connected to dev-001, so it should be impacted
    assert "dev-005" in impacted_ids


def test_get_graph_data_structure(memory_db):
    """get_graph_data returns correct structure with nodes and edges."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    data = get_graph_data()
    assert "nodes" in data
    assert "edges" in data
    assert len(data["nodes"]) == 5
    assert len(data["edges"]) == 5


def test_find_critical_links(memory_db):
    """Find bridges (single points of failure) in the topology."""
    conn = open_connection()
    _seed_topology(conn)
    conn.close()

    critical = find_critical_links()
    link_ids = [c["link_id"] for c in critical]
    # link-5 (dev-001↔dev-005) is a bridge — dev-005 only connects through it
    assert "link-5" in link_ids


def test_seed_topology_updates_database(memory_db):
    """seed_topology_from_inventory should persist links from inventory.yaml."""
    import os
    original = os.environ.get("INVENTORY_PATH")
    test_inv = "tests/test_inventory_topology.yaml"
    test_yaml = """
    links:
      - from: dev-001
        to: dev-002
        type: fiber
        distance_km: 1.0
    devices:
      - city: Test
        host: localhost
        id: dev-001
        name: Test Device 1
        owner_client: cliente1
        port: 18001
        type: router
      - city: Test
        host: localhost
        id: dev-002
        name: Test Device 2
        owner_client: cliente2
        port: 18002
        type: switch
    """
    with open(test_inv, "w") as f:
        f.write(test_yaml)
    os.environ["INVENTORY_PATH"] = test_inv

    try:
        import src.monitor as mon_module
        import src.topology as topo_module

        # Patch INVENTORY_PATH in both modules for this test
        mon_module.INVENTORY_PATH = test_inv
        topo_module.INVENTORY_PATH = test_inv

        # Seed devices first (since links reference them)
        def _seed(conn):
            root = conn.root()
            for dev_data in [
                {"device_id": "dev-001", "name": "Test 1", "device_type": "router",
                 "host": "localhost", "port": 18001, "owner_client": "cliente1"},
                {"device_id": "dev-002", "name": "Test 2", "device_type": "switch",
                 "host": "localhost", "port": 18002, "owner_client": "cliente2"},
            ]:
                dev = Device(**dev_data)
                root["devices"][dev_data["device_id"]] = dev

        with_retry(_seed)

        count = seed_topology_from_inventory()
        assert count == 1

        # Verify link was persisted
        conn = open_connection()
        root = conn.root()
        assert len(root["links"]) == 1
        link = list(root["links"].values())[0]
        assert link.source_id == "dev-001"
        assert link.target_id == "dev-002"
        transaction.abort()
        conn.close()
    finally:
        os.environ.pop("INVENTORY_PATH", None)
        os.environ["INVENTORY_PATH"] = original or ""
        try:
            os.unlink(test_inv)
        except OSError:
            pass

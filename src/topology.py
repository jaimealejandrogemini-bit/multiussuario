"""Network topology graph management using NetworkX.

Provides graph-based operations for telecom network analysis:
  - Path finding between devices
  - Impact analysis (what fails when a device goes down)
  - Critical link detection (single points of failure)
  - Topology seeding from inventory.yaml
"""

from __future__ import annotations

import logging
from typing import Any

import networkx as nx
import transaction
from ZODB.Connection import Connection

from src.db import open_connection, with_retry
from src.models import Link

logger = logging.getLogger(__name__)


def _build_graph(conn: Connection) -> nx.Graph:
    """Build a NetworkX graph from ZODB links and devices.

    Args:
        conn: An open ZODB connection.

    Returns:
        A NetworkX Graph with device_id nodes and link edges.
        Node attributes: name, type, status, city
        Edge attributes: link_id, type, distance_km
    """
    root = conn.root()
    G = nx.Graph()

    for dev_id, dev in root["devices"].items():
        G.add_node(
            dev_id,
            name=dev.name,
            type=dev.device_type,
            status=dev.status,
            city=getattr(dev, "location_city", "Unknown"),
        )

    for link_id, link in root["links"].items():
        G.add_edge(
            link.source_id,
            link.target_id,
            link_id=link_id,
            type=link.link_type,
            distance_km=link.distance_km,
            status=link.status,
        )

    return G


def get_graph_data() -> dict[str, Any]:
    """Return serializable graph data (nodes + edges) for API / GUI.

    Generates realistic simulated telemetry (optical power, temperature) using
    a deterministic hash of the device_id so values are consistent across
    refreshes but distinct per device.
    """
    import hashlib

    def _sim_value(device_id: str, base: float, spread: float) -> float:
        h = int(hashlib.md5(device_id.encode()).hexdigest()[:8], 16)
        return round(base + (h % 1000) / 1000 * spread, 1)

    conn = open_connection()
    try:
        root = conn.root()
        nodes = [
            {
                "id": dev_id,
                "label": dev.name,
                "type": dev.device_type,
                "status": dev.status,
                "city": getattr(dev, "location_city", "Unknown"),
                "power": _sim_value(dev_id, -25.0, 15.0),
                "temperature": _sim_value(dev_id, 35.0, 25.0),
                "uplink": getattr(dev, "uplink_id", None),
                "owner": getattr(dev, "owner_client", ""),
            }
            for dev_id, dev in root["devices"].items()
        ]
        edges = [
            {
                "from": link.source_id,
                "to": link.target_id,
                "id": link.link_id,
                "type": link.link_type,
                "distance_km": link.distance_km,
                "latency_ms": getattr(link, "latency_ms", 0.0),
                "status": link.status,
            }
            for link in root["links"].values()
        ]
        transaction.abort()
        return {"nodes": nodes, "edges": edges}
    finally:
        conn.close()


def seed_topology_from_inventory() -> int:
    """Load links from inventory.yaml and persist them as Link objects in ZODB.

    Skips duplicates (links whose source+target already exist). Returns the
    number of new links seeded.
    """
    import yaml

    from src.monitor import INVENTORY_PATH

    try:
        with open(INVENTORY_PATH, encoding="utf-8-sig") as f:
            inventory = yaml.safe_load(f)
    except FileNotFoundError:
        logger.warning("Inventory file not found: %s", INVENTORY_PATH)
        return 0

    raw_links: list[dict] = inventory.get("links") or []
    if not raw_links:
        logger.info("No links found in inventory.")
        return 0

    def _write(conn: Connection) -> int:
        root = conn.root()
        existing: set[tuple[str, str]] = set()
        for link in root["links"].values():
            key = tuple(sorted([link.source_id, link.target_id]))
            existing.add(key)

        count = 0
        for raw in raw_links:
            src = raw["from"]
            tgt = raw["to"]
            key = tuple(sorted([src, tgt]))
            if key in existing:
                continue
            link_id = f"link-{src}-{tgt}"
            link = Link(
                link_id=link_id,
                source_id=src,
                target_id=tgt,
                link_type=raw.get("type", "fiber"),
                distance_km=raw.get("distance_km", 0.0),
                status="unknown",
            )
            root["links"][link_id] = link
            existing.add(key)
            count += 1

        if count:
            logger.info("Seeded %d new link(s) into topology.", count)
        return count

    return with_retry(_write)


def find_path(source_id: str, target_id: str) -> list[str] | None:
    """Find the shortest path between two devices in the topology.

    Args:
        source_id: Device ID of the source node.
        target_id: Device ID of the target node.

    Returns:
        Ordered list of device IDs forming the shortest path,
        or None if no path exists between the devices.
    """
    conn = open_connection()
    try:
        G = _build_graph(conn)
        transaction.abort()
        try:
            return nx.shortest_path(G, source=source_id, target=target_id)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return None
    finally:
        conn.close()


def find_all_paths(
    source_id: str, target_id: str, max_paths: int = 5
) -> list[list[str]]:
    """Find all simple paths between two devices (up to ``max_paths``).

    Useful for finding redundant routes in a meshed network.

    Args:
        source_id: Source device ID.
        target_id: Target device ID.
        max_paths: Maximum number of paths to return.

    Returns:
        List of paths, each an ordered list of device IDs.
    """
    conn = open_connection()
    try:
        G = _build_graph(conn)
        transaction.abort()
        paths: list[list[str]] = []
        try:
            for i, path in enumerate(
                nx.all_simple_paths(G, source=source_id, target=target_id)
            ):
                if i >= max_paths:
                    break
                paths.append(path)
        except nx.NodeNotFound:
            pass
        return paths
    finally:
        conn.close()


def find_impacted_devices(device_id: str) -> list[dict[str, Any]]:
    """When a device goes down, find ALL downstream devices that lose connectivity.

    In a telecom network, a single fiber cut can cascade. This method finds
    every device that becomes disconnected from the rest of the network when
    ``device_id`` is removed. Only devices that were in the SAME connected
    component as ``device_id`` before removal are considered. An isolated
    node (no links) is never "impacted".

    Args:
        device_id: The device that has failed.

    Returns:
        List of impacted device dicts with ``id``, ``name``, ``status`` keys.
    """
    conn = open_connection()
    try:
        root = conn.root()
        G = _build_graph(conn)

        if device_id not in G:
            return []

        # Get all nodes in the same component as device_id
        pre_cc = nx.node_connected_component(G, device_id)
        # Isolated node impacts nobody
        if len(pre_cc) <= 1:
            return []

        G.remove_node(device_id)

        if not G.nodes:
            return []

        # After removal, remaining nodes from the original component split
        # into one or more new components. Find the largest one.
        remaining_from_original = [n for n in G.nodes if n in pre_cc]
        if not remaining_from_original:
            return []

        post_ccs = list(nx.connected_components(G))
        # Find post-removal components that contain original nodes
        original_post_ccs = [
            cc for cc in post_ccs
            if any(n in pre_cc for n in cc)
        ]
        if not original_post_ccs:
            return []

        # The largest post-removal component of original nodes is the "survivor"
        largest = max(original_post_ccs, key=len)
        # Everything else that was in the original component is "impacted"
        impacted_ids = [n for n in remaining_from_original if n not in largest]

        result = []
        for node_id in impacted_ids:
            dev = root["devices"].get(node_id)
            result.append({
                "id": node_id,
                "name": dev.name if dev else node_id,
                "status": "down",
            })
        transaction.abort()
        return result
    finally:
        conn.close()


def find_critical_links() -> list[dict[str, Any]]:
    """Find links whose removal would partition the network (bridges).

    These are single points of failure — if one of these links goes down,
    the network splits into disconnected components.

    Returns:
        List of critical link dicts with ``link_id``, ``source``, ``target``.
    """
    conn = open_connection()
    try:
        G = _build_graph(conn)
        original_components = nx.number_connected_components(G)

        critical: list[dict[str, Any]] = []
        for u, v, data in G.edges(data=True):
            G_copy = G.copy()
            G_copy.remove_edge(u, v)
            if nx.number_connected_components(G_copy) > original_components:
                critical.append({
                    "link_id": data.get("link_id", f"{u}-{v}"),
                    "source": u,
                    "target": v,
                })
        transaction.abort()
        return critical
    finally:
        conn.close()


def get_network_diameter() -> float:
    """Return the network diameter (longest shortest path between any two nodes).

    In telecom terms: the maximum number of hops between any two devices.
    """
    conn = open_connection()
    try:
        G = _build_graph(conn)
        transaction.abort()
        if G.nodes and nx.is_connected(G):
            return nx.diameter(G)
        return float("inf")
    finally:
        conn.close()

"""
Build the sensor topology graph (Kraken nodes, hosts, sensors and data channels).

The graph is computed from the documents stored in the configuration database and rendered as-is by the frontend.
:func:`build_graph` is a pure function: it takes lists of JSON-safe dicts and returns a JSON-safe dict.

Output format
-------------
.. code-block:: text

    {
        "nodes": [Node, ...],   # sorted, see "Ordering" below
        "edges": [Edge, ...],   # sorted by id
        "stats": Stats,
    }

Node::

    {
        "id": str,           # unique, stable id, see "Node ids"
        "kind": str,         # "kraken" | "host" | "discovery" | "orphans" | "sensor" | "channel"
        "label": str,        # human-readable name
        "enabled": bool,     # effective state: False if the entry or anything it depends on is disabled
        "invalid": bool,     # True if the document failed validation (it carried an "_invalid" key)
        "flags": [str],      # problems/hints, sorted: "invalid", "orphan", "conflict", "no_hosts", "disabled"
        "data": {...},       # kind specific details, see below
        "ref": {"collection": str, "id": str} | None,  # the configuration document to edit, if any
    }

Edge::

    {"id": "<kind>:<source>-><target>", "source": node id, "target": node id, "kind": str}

Edge kinds: ``serves`` (kraken -> host), ``connects`` (host -> generic sensor, or orphans -> generic sensor),
``may_discover`` (tinkerforge/labnode host -> discovery group), ``contains`` (discovery group -> sensor) and
``publishes`` (sensor -> channel).

Node ids and kinds
------------------
``kraken:any``
    Virtual root "Any node (unassigned)". Serves all hosts without a node id (``None``, missing or the zero UUID),
    which are handled by every running daemon. Always present. ``data``: ``node_id`` (None), ``virtual`` (True).
``kraken:<uuid>``
    One per distinct node id assigned to a host. ``data``: ``node_id``, ``virtual`` (False). An unparsable node id
    (only possible for invalid documents) is kept verbatim and the node is flagged ``invalid``.
``host:<doc id>``
    A SensorHost. ``data``: ``hostname``, ``port``, ``board``, ``pad``, ``sad``, ``driver``, ``node_id``,
    ``description``, ``reconnect_interval``, ``self_enabled``.
``discovery:<driver>``
    One group per runtime-matched driver (``tinkerforge``, ``labnode``) that has a host or a sensor. Tinkerforge and
    LabNode sensors are not linked to a host in the database; the daemon finds them by uid on every host of that
    driver. ``data``: ``driver``, ``collection``, ``hosts`` (number of hosts of the driver). Flagged ``no_hosts`` if
    sensors exist but no host could discover them.
``orphans``
    Virtual parent of generic sensors whose ``host`` does not exist. Only present if needed.
``sensor:<subkind>:<doc id>``
    A sensor document, ``subkind`` (its ``type``) is ``generic``, ``tinkerforge`` or ``labnode``. ``data``:
    ``subkind``, ``self_enabled``, ``description``, ``channels`` (number of channels) and for generic sensors
    ``driver``, ``host``, ``interval``, for the others ``uid``. Flagged ``orphan`` if the host is missing.
``channel:<topic>``
    One per published MQTT topic, so the frontend can derive the live plot link from the id. ``data``: ``topic``,
    ``unit``, ``sid``, ``interval``, ``sensor`` (uuid), ``description`` of the first publisher and ``publishers``, the
    list of all publishers (``{"sensor", "node", "sid", "interval", "unit"}``) in the natural order of the labels of
    their sensors and their sids, the node id last. If more than one sensor (or sid) publishes the topic, the channel is
    flagged ``conflict``. The ``interval`` of a channel of a generic sensor is the one of its sensor.

Effective ``enabled``: a host is enabled if its document is; a generic sensor if it and its host are; a
tinkerforge/labnode sensor if it is and at least one enabled host can discover it; a discovery group if it has an
enabled host; a channel if any publisher is enabled. Kraken nodes are always enabled, the orphans node never is.
Nodes whose own document is disabled carry the ``disabled`` flag.

Ordering
--------
Nodes are sorted by kind (kraken, host, discovery, orphans, sensor, channel), then by label in natural order, then by
id; ``kraken:any`` always comes first. The natural order compares labels case-insensitively and numbers in them by
their value, so "West PID 2" comes before "West PID 10" (see :func:`natural_key`). Edges are sorted by id. The
output only depends on the input contents, not on the order of the input lists.

Stats::

    {"kraken_nodes", "hosts", "sensors", "channels", "disabled", "invalid", "orphans", "conflicts", "nodes", "edges"}

``kraken_nodes`` excludes the virtual root, ``disabled`` counts nodes whose effective state is disabled (kraken and
orphans nodes excluded).

Example: one unassigned tinkerforge host and one generic sensor on it::

    {"nodes": [
        {"id": "kraken:any", "kind": "kraken", "label": "Any node (unassigned)", ...},
        {"id": "host:h1", "kind": "host", "label": "Lab", "ref": {"collection": "hosts", "id": "h1"}, ...},
        {"id": "sensor:generic:s1", "kind": "sensor", "label": "DMM", ...},
        {"id": "channel:sensors/dmm", "kind": "channel", "label": "sensors/dmm", ...}],
     "edges": [
        {"id": "connects:host:h1->sensor:generic:s1", "source": "host:h1", "target": "sensor:generic:s1",
         "kind": "connects"},
        {"id": "publishes:sensor:generic:s1->channel:sensors/dmm", ..., "kind": "publishes"},
        {"id": "serves:kraken:any->host:h1", ..., "kind": "serves"}],
     "stats": {...}}
"""

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from core.sorting import natural_key

ANY_NODE_ID = "kraken:any"
ORPHANS_ID = "orphans"

KIND_ORDER = {"kraken": 0, "host": 1, "discovery": 2, "orphans": 3, "sensor": 4, "channel": 5}

# The collection slug of each sensor subkind
SENSOR_COLLECTIONS = {
    "generic": "generic-sensors",
    "tinkerforge": "tinkerforge-sensors",
    "labnode": "labnode-sensors",
}

# Host drivers whose sensors are discovered at runtime (the subkind of the sensors) -> label of the discovery group
DISCOVERY_DRIVERS = {
    "tinkerforge": "Tinkerforge devices — matched by UID at runtime",
    "labnode": "LabNode devices — matched by UID at runtime",
}

# The host driver names of each discovery driver. The sensor daemon registers its Tinkerforge transport as
# "tinkerforge2" (sensors/transports/tinkerforge.py); the plain name is accepted as well.
DISCOVERY_HOST_DRIVERS = {
    "tinkerforge": frozenset({"tinkerforge", "tinkerforge2"}),
    "labnode": frozenset({"labnode"}),
}


def _normalize_uuid(value: Any) -> str | None:
    """
    Normalize a UUID given as string: the canonical lower-case UUID, the value as string if it is not a UUID, or None
    if the value is None or empty.
    """
    if value is None or value == "":
        return None
    try:
        return str(UUID(str(value)))
    except ValueError:
        return str(value)


def _is_invalid(doc: dict[str, Any]) -> bool:
    """Return True if the document failed validation."""
    return bool(doc.get("_invalid"))


def _text(value: Any) -> str | None:
    """Return the value if it is a non-empty string, otherwise None."""
    return value if isinstance(value, str) and value else None


def _address(doc: Mapping[str, Any]) -> str | None:
    """
    Return the address of a host: ``hostname:port``, an IPv6 address in brackets, so that the port can be told from the
    address, or the GPIB address of a host on a board, ``board 0 · pad 5``, with its secondary address
    ``board 0 · pad 5 · sad 96`` (0 is none). None if it has neither.
    """
    hostname, port, board = doc.get("hostname"), doc.get("port"), doc.get("board")
    if hostname is None:
        secondary = f" · sad {doc['sad']}" if doc.get("sad") else ""
        return None if board is None else f"board {board} · pad {doc.get('pad')}{secondary}"
    host = str(hostname)
    return f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"


class _GraphBuilder:
    """Collects nodes and edges while the graph is built."""

    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, Any]] = {}

    def add_node(  # pylint: disable=too-many-arguments
        self,
        node_id: str,
        kind: str,
        label: str,
        *,
        enabled: bool,
        invalid: bool = False,
        data: dict[str, Any] | None = None,
        ref: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        """
        Add a node to the graph.

        Parameters
        ----------
        node_id: str
            The unique id of the node.
        kind: str
            The node kind.
        label: str
            The label shown to the user.
        enabled: bool
            The effective enabled state.
        invalid: bool
            True if the underlying document failed validation.
        data: dict, optional
            Kind specific details.
        ref: tuple of str, optional
            The collection slug and document id of the configuration document.

        Returns
        -------
        dict
            The node.
        """
        node: dict[str, Any] = {
            "id": node_id,
            "kind": kind,
            "label": label,
            "enabled": enabled,
            "invalid": invalid,
            "flags": ["invalid"] if invalid else [],
            "data": data or {},
            "ref": {"collection": ref[0], "id": ref[1]} if ref else None,
        }
        self.nodes[node_id] = node
        return node

    def add_edge(self, source: str, target: str, kind: str) -> None:
        """Add an edge of `kind` between the nodes with the ids `source` and `target`; duplicates are merged."""
        edge_id = f"{kind}:{source}->{target}"
        self.edges[edge_id] = {"id": edge_id, "source": source, "target": target, "kind": kind}

    def result(self) -> dict[str, Any]:
        """Return the sorted graph including the statistics."""
        for node in self.nodes.values():
            node["flags"] = sorted(set(node["flags"]))
        nodes = sorted(
            self.nodes.values(),
            key=lambda node: (
                node["id"] != ANY_NODE_ID,
                KIND_ORDER[node["kind"]],
                natural_key(node["label"]),
                node["id"],
            ),
        )
        edges = sorted(self.edges.values(), key=lambda edge: edge["id"])

        def count(kind: str) -> int:
            return sum(1 for node in nodes if node["kind"] == kind)

        stats = {
            "kraken_nodes": count("kraken") - 1,
            "hosts": count("host"),
            "sensors": count("sensor"),
            "channels": count("channel"),
            "disabled": sum(1 for node in nodes if not node["enabled"] and node["kind"] not in ("kraken", "orphans")),
            "invalid": sum(1 for node in nodes if node["invalid"]),
            "orphans": sum(1 for node in nodes if "orphan" in node["flags"]),
            "conflicts": sum(1 for node in nodes if "conflict" in node["flags"]),
            "nodes": len(nodes),
            "edges": len(edges),
        }
        return {"nodes": nodes, "edges": edges, "stats": stats}


class _Channels:
    """Collects the publishers of each topic before the channel nodes are created."""

    def __init__(self) -> None:
        self.publishers: dict[str, list[dict[str, Any]]] = {}

    def add(  # pylint: disable=too-many-arguments
        self, topic: Any, sensor: dict[str, Any], *, sid: str | None, entry: dict[str, Any], enabled: bool
    ) -> None:
        """
        Register a sensor publishing a topic. Entries without a valid topic are ignored.

        Parameters
        ----------
        topic: Any
            The MQTT topic.
        sensor: dict
            The sensor node publishing the topic.
        sid: str or None
            The sid of the channel within its sensor, None if it has none (an invalid document).
        entry: dict
            The channel holding interval, unit and description.
        enabled: bool
            The effective enabled state of this publisher.
        """
        if not _text(topic):
            return
        self.publishers.setdefault(topic, []).append(
            {
                "sensor": sensor["ref"]["id"],
                "node": sensor["id"],
                "label": sensor["label"],
                "sid": sid,
                "interval": entry.get("interval"),
                "unit": entry.get("unit"),
                "description": entry.get("description"),
                "enabled": enabled,
            }
        )

    def build(self, graph: _GraphBuilder) -> None:
        """Add the channel nodes and publish edges to the graph."""
        for topic, publishers in self.publishers.items():
            publishers.sort(
                key=lambda publisher: (
                    natural_key(publisher["label"]),
                    publisher["label"],
                    natural_key(publisher["sid"] or ""),
                    publisher["sid"] or "",
                    publisher["node"],
                )
            )
            first = publishers[0]
            node = graph.add_node(
                f"channel:{topic}",
                "channel",
                topic,
                enabled=any(publisher["enabled"] for publisher in publishers),
                data={
                    "topic": topic,
                    "unit": first["unit"],
                    "sid": first["sid"],
                    "interval": first["interval"],
                    "sensor": first["sensor"],
                    "description": first["description"],
                    "publishers": [
                        {key: publisher[key] for key in ("sensor", "node", "sid", "interval", "unit")}
                        for publisher in publishers
                    ],
                },
            )
            if len(publishers) > 1:
                node["flags"].append("conflict")
            for publisher in publishers:
                graph.add_edge(publisher["node"], node["id"], "publishes")


def _sensor_node(
    graph: _GraphBuilder, doc: dict[str, Any], subkind: str, data: dict[str, Any], *, parent_enabled: bool
) -> dict[str, Any]:
    """
    Add a sensor node.

    Parameters
    ----------
    graph: _GraphBuilder
        The graph to add the node to.
    doc: dict
        The sensor document.
    subkind: str
        ``generic``, ``tinkerforge`` or ``labnode``.
    data: dict
        Subkind specific details.
    parent_enabled: bool
        True if whatever runs the sensor is enabled.

    Returns
    -------
    dict
        The node.
    """
    doc_id = str(doc["id"])
    self_enabled = doc.get("enabled", True) is not False
    node = graph.add_node(
        f"sensor:{subkind}:{doc_id}",
        "sensor",
        # Without a label, the id of its document, which finds the sensor in the configuration database
        _text(doc.get("label")) or doc_id,
        enabled=self_enabled and parent_enabled,
        invalid=_is_invalid(doc),
        data={"subkind": subkind, "self_enabled": self_enabled, "description": doc.get("description"), **data},
        ref=(SENSOR_COLLECTIONS[subkind], doc_id),
    )
    if not self_enabled:
        node["flags"].append("disabled")
    return node


def _channel_entries(doc: dict[str, Any]) -> list[Any]:
    """The entries of ``channels`` of a sensor document, empty if it is no list (an invalid document)."""
    entries = doc.get("channels")
    return entries if isinstance(entries, list) else []


def _add_channels(channels: _Channels, node: dict[str, Any], entries: list[Any], defaults: dict[str, Any]) -> None:
    """Register the topics of the channels of a sensor node. `defaults` are the settings a channel does not have."""
    for entry in entries:
        if isinstance(entry, dict):
            sid = str(entry["sid"]) if "sid" in entry else None
            channels.add(entry.get("topic"), node, sid=sid, entry=defaults | entry, enabled=node["enabled"])


def _is_uuid(value: str) -> bool:
    """Return True if the string is a UUID."""
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _kraken_node(graph: _GraphBuilder, node_id: str | None) -> str:
    """
    Return the id of the kraken node that serves the hosts with the given node id, adding the node if it is new.

    Parameters
    ----------
    graph: _GraphBuilder
        The graph to add the node to.
    node_id: str or None
        The normalized ``node_id`` of a host, see :func:`_normalize_uuid`.

    Returns
    -------
    str
        The id of the node of this Kraken node, :data:`ANY_NODE_ID` for hosts that are not assigned to one (no node id
        or the nil UUID). A node id that is no UUID gets a node flagged as invalid.
    """
    if node_id is None or node_id == str(UUID(int=0)):
        return ANY_NODE_ID
    kraken_id = f"kraken:{node_id}"
    if kraken_id not in graph.nodes:
        graph.add_node(
            kraken_id,
            "kraken",
            f"Kraken {node_id}",
            enabled=True,
            invalid=not _is_uuid(node_id),
            data={"node_id": node_id, "virtual": False},
        )
    return kraken_id


def _add_hosts(graph: _GraphBuilder, hosts: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """
    Add the kraken and host nodes of the SensorHost documents `hosts`.

    Returns
    -------
    dict
        The host nodes by their normalized document id.
    """
    graph.add_node(
        ANY_NODE_ID, "kraken", "Any node (unassigned)", enabled=True, data={"node_id": None, "virtual": True}
    )
    host_nodes: dict[str, dict[str, Any]] = {}
    for doc in hosts:
        node_id = _normalize_uuid(doc.get("node_id"))
        kraken_id = _kraken_node(graph, node_id)
        doc_id = str(doc["id"])
        enabled = doc.get("enabled", True) is not False
        node = graph.add_node(
            f"host:{doc_id}",
            "host",
            _text(doc.get("label")) or _address(doc) or doc_id,
            enabled=enabled,
            invalid=_is_invalid(doc),
            data={
                "hostname": doc.get("hostname"),
                "port": doc.get("port"),
                "board": doc.get("board"),
                "pad": doc.get("pad"),
                "sad": doc.get("sad"),
                "driver": doc.get("driver"),
                "node_id": node_id,
                "description": doc.get("description"),
                "reconnect_interval": doc.get("reconnect_interval"),
                "self_enabled": enabled,
            },
            ref=("hosts", doc_id),
        )
        if not enabled:
            node["flags"].append("disabled")
        graph.add_edge(kraken_id, node["id"], "serves")
        host_nodes[_normalize_uuid(doc_id) or doc_id] = node
    return host_nodes


def _add_generic_sensors(
    graph: _GraphBuilder, channels: _Channels, sensors: Iterable[dict[str, Any]], host_nodes: dict[str, dict[str, Any]]
) -> None:
    """
    Add the generic sensors, which are linked to a host in the database.

    Parameters
    ----------
    graph: _GraphBuilder
        The graph to add the nodes to.
    channels: _Channels
        Collects the published topics.
    sensors: Iterable of dict
        The generic sensor documents.
    host_nodes: dict
        The host nodes by their normalized document id.
    """
    for doc in sensors:
        host_id = _normalize_uuid(doc.get("host"))
        host = host_nodes.get(host_id) if host_id is not None else None
        entries = _channel_entries(doc)
        node = _sensor_node(
            graph,
            doc,
            "generic",
            {
                "driver": doc.get("driver"),
                "host": host_id,
                "interval": doc.get("interval"),
                "channels": len(entries),
            },
            parent_enabled=host is not None and host["enabled"],
        )
        if host is None:
            if ORPHANS_ID not in graph.nodes:
                graph.add_node(ORPHANS_ID, "orphans", "Missing host", enabled=False)
            node["flags"].append("orphan")
            graph.add_edge(ORPHANS_ID, node["id"], "connects")
        else:
            graph.add_edge(host["id"], node["id"], "connects")
        # The sensor is read as a whole: its channels share its interval
        _add_channels(channels, node, entries, {"interval": doc.get("interval")})


def _add_discovery_group(
    graph: _GraphBuilder, driver: str, host_nodes: dict[str, dict[str, Any]], has_sensors: bool
) -> dict[str, Any] | None:
    """
    Add the discovery group of a driver and link the hosts of that driver to it.

    Parameters
    ----------
    graph: _GraphBuilder
        The graph to add the node to.
    driver: str
        The host driver discovering the sensors.
    host_nodes: dict
        The host nodes by their normalized document id.
    has_sensors: bool
        True if sensors of this driver are configured.

    Returns
    -------
    dict or None
        The group node or None if the driver is not used at all.
    """
    # The driver of an invalid document may be anything, e.g. a list, which cannot even be looked up
    drivers = DISCOVERY_HOST_DRIVERS[driver]
    hosts = [host for host in host_nodes.values() if _text(host["data"]["driver"]) in drivers]
    if not hosts and not has_sensors:
        return None
    group = graph.add_node(
        f"discovery:{driver}",
        "discovery",
        DISCOVERY_DRIVERS[driver],
        enabled=any(host["enabled"] for host in hosts),
        data={"driver": driver, "collection": SENSOR_COLLECTIONS[driver], "hosts": len(hosts)},
    )
    if not hosts:
        group["flags"].append("no_hosts")
    for host in hosts:
        graph.add_edge(host["id"], group["id"], "may_discover")
    return group


def _add_discovered_sensors(
    graph: _GraphBuilder,
    channels: _Channels,
    driver: str,
    sensors: list[dict[str, Any]],
    host_nodes: dict[str, dict[str, Any]],
) -> None:
    """
    Add the sensors of a driver that are discovered at runtime and their discovery group.

    Parameters
    ----------
    graph: _GraphBuilder
        The graph to add the nodes to.
    channels: _Channels
        Collects the published topics.
    driver: str
        The host driver discovering the sensors.
    sensors: list of dict
        The sensor documents.
    host_nodes: dict
        The host nodes by their normalized document id.
    """
    group = _add_discovery_group(graph, driver, host_nodes, bool(sensors))
    if group is None:
        return
    for doc in sensors:
        entries = _channel_entries(doc)
        node = _sensor_node(
            graph,
            doc,
            driver,
            {"uid": doc.get("uid"), "channels": len(entries)},
            parent_enabled=group["enabled"],
        )
        graph.add_edge(group["id"], node["id"], "contains")
        _add_channels(channels, node, entries, {})


def build_graph(
    hosts: list[dict[str, Any]],
    generic_sensors: list[dict[str, Any]],
    tinkerforge_sensors: list[dict[str, Any]],
    labnode_sensors: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Build the topology graph from the configuration documents. See the module docstring for the output format.

    Parameters
    ----------
    hosts: list of dict
        The SensorHost documents.
    generic_sensors: list of dict
        The generic sensor documents.
    tinkerforge_sensors: list of dict
        The Tinkerforge sensor documents.
    labnode_sensors: list of dict
        The LabNode sensor documents.

    Returns
    -------
    dict
        The graph as ``{"nodes": [...], "edges": [...], "stats": {...}}``.
    """
    graph = _GraphBuilder()
    channels = _Channels()
    host_nodes = _add_hosts(graph, hosts)
    _add_generic_sensors(graph, channels, generic_sensors, host_nodes)
    _add_discovered_sensors(graph, channels, "tinkerforge", tinkerforge_sensors, host_nodes)
    _add_discovered_sensors(graph, channels, "labnode", labnode_sensors, host_nodes)
    channels.build(graph)
    return graph.result()

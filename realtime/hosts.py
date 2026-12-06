"""The MQTT brokers: ``host[:port]``, comma-separated, as the sensor daemon takes them (``MQTT_HOST``)."""

import ipaddress
import re

# A host with an optional port: Either "[IPv6 address]:port" or "hostname:port". Same syntax as the sensor daemon.
HOST_PORT_REGEX = re.compile(r"^(?:\[(?P<ipv6>[^\]]+)\]|(?P<hostname>[^:\[\]]+))(?::(?P<port>[0-9]{1,5}))?$")
HOSTNAME_LABEL_REGEX = re.compile(r"^[0-9A-Za-z_](?:[0-9A-Za-z_-]{0,61}[0-9A-Za-z_])?$")
DEFAULT_MQTT_PORT = 1883


def parse_host(host: str) -> tuple[str, int]:
    """
    Parse a hostname, IPv4 or IPv6 address with an optional port. IPv6 addresses must be enclosed in brackets.

    Parameters
    ----------
    host: str
        The host to parse, e.g. "example.com:1883", "mqtt_broker", "192.168.1.2:1883" or "[::1]:1883".

    Returns
    -------
    tuple of str and int
        The hostname or address and the port. If no port or port 0 is given, the MQTT default port 1883 is returned.

    Raises
    ------
    ValueError
        If the host is not a valid hostname, address or port.
    """
    match = HOST_PORT_REGEX.match(host)
    if match is None:
        raise ValueError(f"'{host}' is not a valid hostname.")
    port = int(match.group("port")) if match.group("port") else 0
    if port > 65535:
        raise ValueError(f"'{host}' has an invalid port number.")
    port = port or DEFAULT_MQTT_PORT

    if match.group("ipv6") is not None:
        try:
            return str(ipaddress.IPv6Address(match.group("ipv6"))), port
        except ValueError:
            raise ValueError(f"'{host}' is not a valid IPv6 address.") from None

    hostname = match.group("hostname")
    labels = hostname[:-1].split(".") if hostname.endswith(".") else hostname.split(".")
    if len(hostname) > 255 or not all(HOSTNAME_LABEL_REGEX.match(label) for label in labels):
        raise ValueError(f"'{host}' is not a valid hostname.")
    return hostname, port


def parse_hosts(value: str) -> list[tuple[str, int]]:
    """
    Parse the comma-separated list of MQTT brokers used by the sensor daemon (``MQTT_HOST``).

    Parameters
    ----------
    value: str
        Either a single host or a comma-separated list of hosts, e.g. "broker1:1883,[::1]:1884,broker2".

    Returns
    -------
    list of tuple of str and int
        The (hostname, port) tuples.

    Raises
    ------
    ValueError
        If one of the hosts is invalid.
    """
    try:
        return [parse_host(host.strip()) for host in value.split(",")]
    except ValueError as exc:
        raise ValueError(f"'{value}' is not a valid hostname or list of hostnames. {exc}") from None


def format_host(host: tuple[str, int]) -> str:
    """
    Format a host as "hostname:port", enclosing IPv6 addresses in brackets.

    Parameters
    ----------
    host: tuple of str and int
        The hostname and port.

    Returns
    -------
    str
        The formatted host.
    """
    hostname, port = host
    return f"[{hostname}]:{port}" if ":" in hostname else f"{hostname}:{port}"

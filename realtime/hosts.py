"""The MQTT brokers: ``host[:port]``, comma-separated, as the sensor daemon takes them (``MQTT_HOST``)."""

import ipaddress
import re

# A host with an optional port: Either "[IPv6 address]:port" or "hostname:port", the syntax of the sensor daemon. The
# hostnames are checked more strictly, see is_hostname().
HOST_PORT_REGEX = re.compile(r"^(?:\[(?P<ipv6>[^\]]+)\]|(?P<hostname>[^:\[\]]+))(?::(?P<port>[0-9]{1,5}))?$")
# A label of a hostname (RFC 1123): letters, digits and hyphens, not at the start or the end, at most 63 characters.
# Internationalized names in their ASCII form (xn--...) are such labels, too.
HOSTNAME_LABEL_REGEX = re.compile(r"^[0-9A-Za-z](?:[0-9A-Za-z-]{0,61}[0-9A-Za-z])?$")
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
        address = ip_address(match.group("ipv6"))
        if address is None or ":" not in address:
            raise ValueError(f"'{host}' is not a valid IPv6 address.")
        return address, port

    hostname = match.group("hostname")
    address = ip_address(hostname)
    if address is not None:
        return address, port
    if not is_hostname(hostname):
        raise ValueError(f"'{host}' is not a valid hostname.")
    return hostname, port


def ip_address(text: str) -> str | None:
    """
    Return the IP address in `text` in its normal form, None if `text` is no IP address.

    Raises
    ------
    ValueError
        If `text` is the unspecified address (0.0.0.0 or ::), which is no host to connect to.
    """
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if address.is_unspecified:
        raise ValueError(f"'{text}' is the unspecified address, not a host.")
    return str(address)


def is_hostname(hostname: str) -> bool:
    """
    Return whether `hostname` is a valid hostname: labels of letters, digits and hyphens (see
    :data:`HOSTNAME_LABEL_REGEX`), at most 253 characters, a trailing dot allowed. The last label is not all digits,
    so that an invalid IPv4 address like 999.1.1.1 is no hostname either.
    """
    name = hostname[:-1] if hostname.endswith(".") else hostname
    labels = name.split(".")
    return len(name) <= 253 and all(HOSTNAME_LABEL_REGEX.match(label) for label in labels) and not labels[-1].isdigit()


def parse_server(server: str) -> tuple[str, int | None]:
    """
    Parse a single hostname or IP address with an optional port, e.g. the SMTP server.

    Parameters
    ----------
    server: str
        The hostname or address, e.g. "smtp.example.com", "smtp.example.com:465", "192.168.1.2", "::1", "[::1]" or
        "[::1]:587". An IPv6 address with a port must be enclosed in brackets.

    Returns
    -------
    tuple of str and int or None
        The hostname, or the address in its normal form (IPv6 without brackets), and the port, None if not given
        (or 0).

    Raises
    ------
    ValueError
        If `server` is neither a valid hostname nor an IP address, or the port is invalid.
    """
    bare = ip_address(server) if server.count(":") > 1 and not server.startswith("[") else None
    if bare is not None:  # An IPv6 address without brackets, so without a port
        return bare, None
    match = HOST_PORT_REGEX.match(server)
    if match is None:
        raise ValueError(f"'{server}' is not a valid hostname or IP address, optionally with a port.")
    port = int(match.group("port") or 0)
    if port > 65535:
        raise ValueError(f"'{server}' has an invalid port number.")
    if match.group("ipv6") is not None:
        address = ip_address(match.group("ipv6"))
        if address is None or ":" not in address:
            raise ValueError(f"'{server}' is not a valid IPv6 address.")
        return address, port or None
    hostname = match.group("hostname")
    address = ip_address(hostname)
    if address is None and not is_hostname(hostname):
        raise ValueError(f"'{server}' is not a valid hostname or IP address, optionally with a port.")
    return address or hostname, port or None


def format_server(host: str, port: int | None) -> str:
    """Format a server of :func:`parse_server` again: "host" or "host:port", an IPv6 address with a port in brackets."""
    return host if port is None else format_host((host, port))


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

"""The MQTT brokers: ``host[:port]``, with TLS ``mqtts://host[:port]``, comma-separated (``MQTT_HOST``)."""

import ipaddress
import re
import ssl
from typing import Any, NamedTuple

# A host with an optional port: Either "[IPv6 address]:port" or "hostname:port", the syntax of the sensor daemon. The
# hostnames are checked more strictly, see is_hostname().
HOST_PORT_REGEX = re.compile(r"^(?:\[(?P<ipv6>[^\]]+)\]|(?P<hostname>[^:\[\]]+))(?::(?P<port>[0-9]{1,5}))?$")
# A label of a hostname (RFC 1123): letters, digits and hyphens, not at the start or the end, at most 63 characters.
# An underscore is not valid, although Docker allows it in the names of containers.
# Internationalized names in their ASCII form (xn--...) are such labels, too.
HOSTNAME_LABEL_REGEX = re.compile(r"^[0-9A-Za-z](?:[0-9A-Za-z-]{0,61}[0-9A-Za-z])?$")
DEFAULT_MQTT_PORT = 1883


MQTTS_PORT = 8883  # The default port with TLS
SCHEMES = {"mqtt": False, "mqtts": True}  # Whether the connection is encrypted


class Broker(NamedTuple):
    """An MQTT broker, see :func:`parse_host`. As a string "host:port", with TLS "mqtts://host:port"."""

    hostname: str
    port: int
    tls: bool = False

    def __str__(self) -> str:
        return f"{'mqtts://' if self.tls else ''}{format_host((self.hostname, self.port))}"

    def client_args(self, insecure: bool = False) -> dict[str, Any]:
        """
        The arguments of :class:`aiomqtt.Client` to connect to the broker. With TLS, its certificate must be valid for
        the hostname and signed by an authority the system trusts (``SSL_CERT_FILE`` names another file of them).

        Parameters
        ----------
        insecure: bool, default=False
            For testing only: accept any certificate. The connection is encrypted, but anyone can pose as the broker.
        """
        context = ssl.create_default_context() if self.tls else None
        if context is not None and insecure:
            context.check_hostname = False  # Must be off before the certificate check can be turned off
            context.verify_mode = ssl.CERT_NONE
        return {"hostname": self.hostname, "port": self.port, "tls_context": context}


def parse_host(host: str) -> Broker:
    """
    Parse a hostname, IPv4 or IPv6 address with an optional port. IPv6 addresses must be enclosed in brackets.

    Parameters
    ----------
    host: str
        The host to parse, e.g. "example.com:1883", "mqtt-broker", "192.168.1.2:1883" or "[::1]:1883", optionally with
        a scheme: "mqtts://example.com" connects with TLS, "mqtt://example.com" without, like no scheme.

    Returns
    -------
    Broker
        The hostname or address, the port and whether to use TLS. If no port or port 0 is given, the default port 1883
        is returned, with TLS 8883.

    Raises
    ------
    ValueError
        If the host is not a valid hostname, address or port.
    """
    scheme, separator, rest = host.rpartition("://")
    if separator and scheme.lower() not in SCHEMES:
        raise ValueError(f"'{scheme}://' is not supported. Use mqtts:// (TLS) or mqtt:// (no encryption).")
    tls = SCHEMES.get(scheme.lower(), False)
    hostname, port = _parse_host_port(rest, f"'{host}' is not a valid hostname.")
    return Broker(hostname, port or (MQTTS_PORT if tls else DEFAULT_MQTT_PORT), tls)


def _parse_host_port(host: str, invalid: str) -> tuple[str, int]:
    """
    Parse "hostname[:port]" or "[IPv6 address][:port]", the syntax shared by :func:`parse_host` and
    :func:`parse_server`.

    Parameters
    ----------
    host: str
        The host to parse.
    invalid: str
        The message of the error if `host` has not this syntax or its hostname is invalid.

    Returns
    -------
    tuple of str and int
        The hostname, or the address in its normal form (IPv6 without brackets), and the port, 0 if not given.

    Raises
    ------
    ValueError
        If the host is not a valid hostname, address or port.
    """
    match = HOST_PORT_REGEX.match(host)
    if match is None:
        raise ValueError(invalid)
    port = int(match.group("port") or 0)
    if port > 65535:
        raise ValueError(f"'{host}' has an invalid port number.")
    if match.group("ipv6") is not None:
        address = ip_address(match.group("ipv6"))
        if address is None or ":" not in address:
            raise ValueError(f"'{host}' is not a valid IPv6 address.")
        return address, port
    hostname = checked_host(match.group("hostname"))
    if hostname is None:
        raise ValueError(invalid)
    return hostname, port


def checked_host(host: str) -> str | None:
    """
    Return `host` if it is a valid hostname (see :func:`is_hostname`), an IP address in its normal form, None if it is
    neither. The check of all servers: MQTT, SMTP and PostgreSQL.

    Raises
    ------
    ValueError
        If `host` is the unspecified address, see :func:`ip_address`.
    """
    return ip_address(host) or (host if is_hostname(host) else None)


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
    Return whether `hostname` is a valid hostname (RFC 952 and RFC 1123, the length of RFC 1035): labels of letters,
    digits and hyphens (see :data:`HOSTNAME_LABEL_REGEX`), at most 253 characters, a trailing dot allowed. The last
    label is not all digits (RFC 3696), so that an invalid IPv4 address like 999.1.1.1 is no hostname either.
    """
    name = hostname[:-1] if hostname.endswith(".") else hostname
    labels = name.split(".")
    valid = all(HOSTNAME_LABEL_REGEX.fullmatch(label) for label in labels)
    return len(name) <= 253 and valid and not labels[-1].isdigit()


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
    invalid = f"'{server}' is not a valid hostname or IP address, optionally with a port."
    host, port = _parse_host_port(server, invalid)
    return host, port or None


def format_server(host: str, port: int | None) -> str:
    """Format a server of :func:`parse_server` again: "host" or "host:port", an IPv6 address with a port in brackets."""
    return host if port is None else format_host((host, port))


def parse_hosts(value: str) -> list[Broker]:
    """
    Parse the comma-separated list of MQTT brokers (``MQTT_HOST``).

    Parameters
    ----------
    value: str
        Either a single host or a comma-separated list of hosts, e.g. "broker1:1883,[::1]:1884,mqtts://broker2".

    Returns
    -------
    list of Broker
        The brokers.

    Raises
    ------
    ValueError
        If one of the hosts is invalid.
    """
    if "@" in value:  # The value may hold a password: it is not repeated
        raise ValueError("The brokers must not contain a user name or password. Use their own settings.")
    try:
        return [parse_host(host.strip()) for host in value.split(",")]
    except ValueError as exc:
        raise ValueError(f"'{value}' is not a valid hostname or list of hostnames. {exc}") from None


def format_host(host: tuple[str, int]) -> str:
    """Format a host (hostname, port) as "hostname:port", enclosing IPv6 addresses in brackets."""
    hostname, port = host
    return f"[{hostname}]:{port}" if ":" in hostname else f"{hostname}:{port}"

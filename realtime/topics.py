"""MQTT topic filters."""

from collections.abc import Iterable


def validate_topic_filter(topic_filter: str) -> None:
    """
    Validate an MQTT topic filter.

    Parameters
    ----------
    topic_filter: str
        A topic or a topic filter with the MQTT wildcards ``+`` (exactly one level) and ``#`` (any number of levels,
        must be the last level).

    Raises
    ------
    ValueError
        If the filter is not a valid MQTT topic filter.
    """
    if not topic_filter or len(topic_filter.encode("utf-8")) > 65535 or "\x00" in topic_filter:
        raise ValueError(f"'{topic_filter}' is not a valid topic filter.")
    levels = topic_filter.split("/")
    for index, level in enumerate(levels):
        if "#" in level and (level != "#" or index != len(levels) - 1):
            raise ValueError(f"'{topic_filter}' is not a valid topic filter. '#' must be the last level.")
        if "+" in level and level != "+":
            raise ValueError(f"'{topic_filter}' is not a valid topic filter. '+' must occupy an entire level.")


# The maximum number of topic filters of a request or a subscription.
MAX_TOPIC_FILTERS = 100


def parse_topic_filters(topic_filters: Iterable[str]) -> tuple[str, ...]:
    """
    Validate a list of topic filters.

    Parameters
    ----------
    topic_filters: Iterable of str
        The topic filters, e.g. the ``topic`` query parameters of a request.

    Returns
    -------
    tuple of str
        The unique topic filters in the given order. Empty if no filter was given.

    Raises
    ------
    ValueError
        If a filter is invalid or there are too many filters.
    """
    unique = tuple(dict.fromkeys(topic_filters))
    if len(unique) > MAX_TOPIC_FILTERS:
        raise ValueError(f"At most {MAX_TOPIC_FILTERS} topics are allowed.")
    for topic_filter in unique:
        validate_topic_filter(topic_filter)
    return unique

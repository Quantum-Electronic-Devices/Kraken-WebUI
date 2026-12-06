"""MQTT topic filters."""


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

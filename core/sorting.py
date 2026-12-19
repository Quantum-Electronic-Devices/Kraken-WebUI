"""Sorting helpers shared by the apps."""

import re

_DIGITS = re.compile(r"([0-9]+)")


def natural_key(text: str) -> tuple[str | int, ...]:
    """
    Return a sort key that orders texts naturally: case-insensitively and with numbers by their value.

    The text is split into runs of text and digits, e.g. "West PID 10" into ("west pid ", 10, ""). The runs alternate
    and always start with a text run, so keys of different texts compare text with text and number with number.

    Parameters
    ----------
    text: str
        The text to sort, e.g. a label.

    Returns
    -------
    tuple of str and int
        The case-folded text runs and the numbers.
    """
    return tuple(int(run) if index % 2 else run.casefold() for index, run in enumerate(_DIGITS.split(text)))

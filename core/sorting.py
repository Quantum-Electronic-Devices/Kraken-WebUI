"""Sorting helpers shared by the apps."""

import re
from collections.abc import Callable, Iterable
from typing import TypeVar

_DIGITS = re.compile(r"([0-9]+)")

T = TypeVar("T")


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


def natural_sorted(items: Iterable[T], key: Callable[[T], str] = str) -> list[T]:
    """
    Return the items sorted naturally by a text, see :func:`natural_key`. Texts with the same key, e.g. "Lab" and "lab"
    or "Lab 2" and "Lab 02", are ordered by the text itself, so the order does not depend on the order of the items.

    Parameters
    ----------
    items: iterable
        The items to sort.
    key: callable, default=str
        The text of an item to sort by. By default the items are the texts.

    Returns
    -------
    list
        The sorted items.
    """
    return sorted(items, key=lambda item: (natural_key(key(item)), key(item)))

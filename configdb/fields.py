"""The values at the field paths of stored documents, like the unique indexes of MongoDB see them."""

from collections.abc import Mapping
from typing import Any


def field_values(document: Mapping[str, Any], path: str) -> list[Any]:
    """
    Return the values of a (dotted) field path of a stored document, like MongoDB indexes them: the path
    ``channels.topic`` gives the topic of every channel. Empty if the document does not have the field.
    """
    values: list[Any] = [document]
    for key in path.split("."):
        items = [item for value in values for item in (value if isinstance(value, list) else [value])]
        values = [item[key] for item in items if isinstance(item, Mapping) and key in item]
    return values


def in_scope(document: Mapping[str, Any], scope: Mapping[str, Any]) -> bool:
    """
    Tell whether a document matches the filter (``partialFilterExpression``) of a partial index: plain field values and
    ``{"$exists": bool}`` or ``{"$type": "string"}``. With any other operator the answer is False: the index is then
    left to the database.
    """
    for path, condition in scope.items():
        values = field_values(document, path)
        if not isinstance(condition, Mapping):
            matches = condition in values
        elif condition == {"$type": "string"}:
            matches = any(isinstance(value, str) for value in values)
        else:
            matches = set(condition) == {"$exists"} and bool(values) == condition["$exists"]
        if not matches:
            return False
    return True


def value_location(document: Mapping[str, Any], path: str, value: Any) -> list[str | int]:
    """
    Return where a value of a field path is in a document, like the location of a validation error: ``["uid"]``, or
    ``["channels", 1, "topic"]`` for the topic of the second channel.
    """
    head, _, rest = path.partition(".")
    items = document.get(head)
    if rest and isinstance(items, list):
        for index, item in enumerate(items):
            if isinstance(item, Mapping) and item.get(rest) == value:
                return [head, index, rest]
    return [head]

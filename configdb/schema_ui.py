"""
The form descriptors of the configuration database.

The forms are generated from a tree of *field descriptors*, derived from the JSON schema of the pydantic models in
:mod:`configdb.schema` (``model.model_json_schema()``), so a change of the daemon schema reaches the user interface by
itself. Only :data:`READ_ONLY_FIELDS` and :data:`FIELD_ANNOTATIONS` know individual fields.

Descriptor format
-----------------
Every descriptor is a JSON object with the following keys:

``name`` (str or null)
    The key of the value in the parent object. ``null`` for list items and the values of a keyed map.
``title`` (str)
    A human readable label.
``description`` (str or null)
    A help text. A field of a nested model has only its own description, not the docstring of the model.
``model`` (str, only for a field of a nested model)
    The name of the model, e.g. ``"FunctionCall"``; the form shows it as the subtitle of the fieldset.
``type`` (str)
    The JSON type of the value: ``"string"``, ``"integer"``, ``"number"``, ``"boolean"``, ``"object"``, ``"array"``,
    ``"union"`` (one of several scalar types, see ``types``) or ``"any"``.
``widget`` (str)
    How to render the value:

    ``"text"``
        A single line text input.
    ``"integer"`` / ``"number"``
        A numeric input. Integers must not have a fractional part.
    ``"checkbox"``
        A boolean.
    ``"select"``
        A choice from ``choices``.
    ``"uuid"``
        A text input that accepts a UUID, e.g. ``"7e3b0f6c-6f9d-4c8e-9b8a-2a1f5b9d3c11"``.
    ``"datetime"``
        An ISO 8601 date and time.
    ``"int-or-string"``
        A text input. The value is sent as an integer if it is an integer literal, otherwise as a string.
    ``"reference"``
        The UUID of a document in the collection whose slug is given by ``reference``. Render it as a selection.
    ``"fieldset"``
        A nested object. Its fields are described by ``fields``.
    ``"list"``
        A list of values. Each item is described by ``items``.
    ``"keyed-map"``
        An object with arbitrary string keys (e.g. the sensor id) and values described by ``values``.
    ``"json"``
        A free-form value (e.g. function arguments), edited as JSON text.
``required`` (bool)
    Whether the key must be present in the parent object. Fields that are not required have a default.
``nullable`` (bool)
    Whether ``null`` is an accepted value.
``read_only`` (bool)
    The value is set by the server and must not be edited (``id``, ``date_created``, ``date_modified``, ``type``).
``has_default`` (bool) and ``default``
    The default value of the field. ``default`` is only present if ``has_default`` is true.
``constraints`` (object)
    Validation constraints using the JSON schema keywords ``minimum``, ``maximum``, ``exclusiveMinimum``,
    ``exclusiveMaximum``, ``multipleOf``, ``minLength``, ``maxLength``, ``pattern``, ``minItems`` and ``maxItems``.
    Only the keywords that apply are present.

Depending on the widget, the following keys are added:

``fields`` (list of descriptors)
    The fields of a ``"fieldset"``, in the order of the model.
``items`` (descriptor)
    The items of a ``"list"``.
``values`` (descriptor)
    The values of a ``"keyed-map"``.
``types`` (list of str)
    The accepted types of a ``"union"``.
``choices`` (list)
    The accepted values of a ``"select"``.
``reference`` (str)
    The slug of the referenced collection.
``key`` (str)
    The field of the items of a ``"list"`` that identifies them, e.g. the sid of a channel. It is unique in the list.
``hint`` (str)
    Additional semantics of the value. ``"kraken-node-id"`` marks the UUID of a Kraken sensor daemon instance.
``by_value`` (object)
    The other fields of the document that depend on this one, by its known values, e.g. the address of a host by its
    driver: ``{"linux-gpib": {"required": ["board", "pad"], "unused": ["hostname", "port"]}}``. The ``unused`` fields
    must keep their default. With any other value, no field is required or unused.

Example, the ``port`` of a sensor host:

.. code-block:: json

    {
        "name": "port", "title": "Port", "description": null, "type": "integer", "widget": "integer",
        "required": false, "nullable": true, "read_only": false, "has_default": true, "default": null,
        "constraints": {"minimum": 1, "maximum": 65535}
    }
"""

from functools import cache
from typing import Any

from kraken_config_models import HOST_ADDRESS_FIELDS
from pydantic import BaseModel

from .schema import GenericSensor, HostBaseModel, SensorBase

# Fields of the top level document that are managed by the server. The type of a sensor is given by its collection.
READ_ONLY_FIELDS = frozenset({"id", "date_created", "date_modified", "type"})


def _address_by_driver() -> dict[str, dict[str, list[str]]]:
    """
    The fields of the address of a host that each driver requires and those it does not use. The secondary GPIB address
    is always optional, but only used together with a primary one.
    """
    names = list(dict.fromkeys(name for required in HOST_ADDRESS_FIELDS.values() for name in required))
    return {
        driver: {
            "required": list(required),
            "unused": [name for name in names if name not in required] + ([] if "pad" in required else ["sad"]),
        }
        for driver, required in HOST_ADDRESS_FIELDS.items()
    }


# Annotations that cannot be derived from the JSON schema. They are applied to the fields of the top level document of
# the given model class and of its subclasses.
FIELD_ANNOTATIONS: dict[type[BaseModel], dict[str, dict[str, Any]]] = {
    HostBaseModel: {"node_id": {"hint": "kraken-node-id"}, "driver": {"by_value": _address_by_driver()}},
    GenericSensor: {"host": {"widget": "reference", "reference": "hosts"}},
    SensorBase: {"channels": {"key": "sid"}},
}

CONSTRAINT_KEYWORDS = (
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "pattern",
    "minItems",
    "maxItems",
)
SCALAR_WIDGETS = {"integer": "integer", "number": "number", "boolean": "checkbox", "string": "text"}
STRING_FORMAT_WIDGETS = {"uuid": "uuid", "date-time": "datetime"}


class _SchemaWalker:
    """Converts a JSON schema to descriptors. Holds the ``$defs`` of the schema to resolve references."""

    def __init__(self, definitions: dict[str, Any]) -> None:
        self.definitions = definitions

    def resolve(self, schema: dict[str, Any]) -> dict[str, Any]:
        """Replace a ``$ref`` by its definition. Keywords next to the reference take precedence."""
        while "$ref" in schema:
            target = self.definitions[schema["$ref"].rsplit("/", 1)[-1]]
            schema = {**target, **{key: value for key, value in schema.items() if key != "$ref"}}
        return schema

    def _model_name(self, schema: dict[str, Any]) -> str | None:
        """The title of the definition ``schema`` refers to (the name of the model), None if it is no reference."""
        if "$ref" not in schema:
            return None
        title: str | None = self.definitions[schema["$ref"].rsplit("/", 1)[-1]].get("title")
        return title

    @staticmethod
    def _is_null(schema: dict[str, Any]) -> bool:
        return schema.get("type") == "null"

    @staticmethod
    def _is_null_list(schema: dict[str, Any]) -> bool:
        """A ``list[None]``, which is used as an alias for the empty list by the daemon."""
        return schema.get("type") == "array" and schema.get("items", {}).get("type") == "null"

    def describe(self, schema: dict[str, Any], name: str | None = None, required: bool = False) -> dict[str, Any]:
        """
        Create the descriptor of a (sub-)schema.

        Parameters
        ----------
        schema: dict
            The JSON schema of the value.
        name: str or None
            The key of the value in its parent object.
        required: bool
            Whether the key must be present in the parent object.

        Returns
        -------
        dict
            The descriptor as documented in the module docstring.
        """
        # The title of a referenced definition is the name of the model, prefer the name of the field.
        title = schema.get("title") or (name.replace("_", " ").title() if name else None)
        # The description of a referenced definition is the docstring of the model, written for developers: a field of
        # a nested model keeps only its own description and names the model instead.
        own_description = schema.get("description")
        model = self._model_name(schema)
        schema = self.resolve(schema)
        descriptor: dict[str, Any] = {
            "name": name,
            "title": title or schema.get("title", ""),
            "description": own_description if model else schema.get("description"),
            "required": required,
            "nullable": False,
            "read_only": False,
            "has_default": "default" in schema,
        }
        if "default" in schema:
            descriptor["default"] = schema["default"]

        raw_variants = schema.get("anyOf", schema.get("oneOf", []))
        variants = [self.resolve(variant) for variant in raw_variants]
        if variants:
            descriptor["nullable"] = any(self._is_null(variant) for variant in variants)
            variants = [variant for variant in variants if not self._is_null(variant)]
            if len(variants) > 1:
                variants = [variant for variant in variants if not self._is_null_list(variant)] or variants[:1]
            if len(variants) == 1:
                schema = variants[0]
                model = model or next(filter(None, map(self._model_name, raw_variants)), None)
                if not model:
                    descriptor["description"] = descriptor["description"] or schema.get("description")
            else:
                types = [variant.get("type") for variant in variants]
                if all(variant_type in SCALAR_WIDGETS for variant_type in types):
                    descriptor.update(type="union", types=types)
                    descriptor["widget"] = "int-or-string" if set(types) == {"integer", "string"} else "json"
                else:
                    descriptor.update(type="any", widget="json")
                descriptor["constraints"] = {}
                return descriptor

        descriptor["constraints"] = {key: schema[key] for key in CONSTRAINT_KEYWORDS if key in schema}
        descriptor.update(self._describe_type(schema))
        if model and name is not None and descriptor.get("widget") == "fieldset":
            descriptor["model"] = model
        return descriptor

    def _describe_type(self, schema: dict[str, Any]) -> dict[str, Any]:
        """Return the type, widget and the widget specific keys of a schema without ``anyOf``."""
        schema_type = schema.get("type")
        if "enum" in schema:
            return {"type": schema_type or "any", "widget": "select", "choices": schema["enum"]}
        if schema_type in SCALAR_WIDGETS:
            widget = STRING_FORMAT_WIDGETS.get(schema.get("format", ""), SCALAR_WIDGETS[schema_type])
            return {"type": schema_type, "widget": widget}
        if schema_type == "array" and schema.get("items"):
            return {"type": "array", "widget": "list", "items": self.describe(schema["items"])}
        if schema_type == "object" and "properties" in schema:
            return {"type": "object", "widget": "fieldset", "fields": self.describe_properties(schema)}
        if schema_type == "object" and isinstance(schema.get("additionalProperties"), dict):
            return {"type": "object", "widget": "keyed-map", "values": self.describe(schema["additionalProperties"])}
        # Free-form lists, dicts and anything else
        return {"type": schema_type if schema_type in ("array", "object") else "any", "widget": "json"}

    def describe_properties(self, schema: dict[str, Any]) -> list[dict[str, Any]]:
        """Return the descriptors of the properties of an object schema."""
        required = set(schema.get("required", []))
        return [
            self.describe(field_schema, name=field_name, required=field_name in required)
            for field_name, field_schema in schema["properties"].items()
        ]


def describe_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """
    Create the descriptor tree of a JSON schema as created by pydantic.

    Parameters
    ----------
    schema: dict
        The JSON schema with its definitions in ``$defs``.

    Returns
    -------
    dict
        The descriptor of the root object.
    """
    return _SchemaWalker(schema.get("$defs", {})).describe(schema, required=True)


@cache
def describe_model(model: type[BaseModel]) -> dict[str, Any]:
    """
    Create the descriptor tree of a document model, including the annotations of the top level fields.

    The result is cached, do not modify it.

    Parameters
    ----------
    model: type[BaseModel]
        The model of the documents of a collection.

    Returns
    -------
    dict
        The descriptor of the document, a ``"fieldset"``.
    """
    # By field name: the id of a sensor is described as ``id``, not by its alias ``_id``
    descriptor = describe_json_schema(model.model_json_schema(by_alias=False))
    annotations: dict[str, dict[str, Any]] = {}
    for base in reversed(model.__mro__):
        for field_name, annotation in FIELD_ANNOTATIONS.get(base, {}).items():
            annotations.setdefault(field_name, {}).update(annotation)
    for field in descriptor["fields"]:
        field["read_only"] = field["name"] in READ_ONLY_FIELDS
        field.update(annotations.get(field["name"], {}))
    return descriptor

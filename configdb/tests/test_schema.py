"""Tests of the data models and the form descriptors derived from them."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import kraken_config_models
from django.test import SimpleTestCase
from pydantic import BaseModel, Field, ValidationError

from configdb.schema import (
    COLLECTIONS,
    Channel,
    GenericSensor,
    HostBaseModel,
    LabnodeChannel,
    LabnodeSensor,
    SensorHostModel,
    TinkerforgeChannel,
    TinkerforgeSensor,
)
from configdb.schema_ui import describe_json_schema, describe_model

from .fixtures import generic_data, gpib_host_data, host_data, labnode_data, tinkerforge_data


def field(descriptor: dict, name: str) -> dict:
    """Return the descriptor of a field of a fieldset."""
    return next(item for item in descriptor["fields"] if item["name"] == name)


class SchemaTests(SimpleTestCase):
    """The models of the daemon (kraken-config-models) and the additions of the web interface."""

    def test_unique_indexes_of_the_daemon(self):
        """
        The unique indexes are those of the collection metadata of the daemon. A slug of the sensors has the indexes
        of its type and the one of the topics, but not the indexes of the other types.
        """
        self.assertEqual(
            {spec.collection: spec.metadata for spec in COLLECTIONS.values()},
            {metadata.name: metadata for metadata in kraken_config_models.COLLECTIONS},
        )
        sensor_indexes = kraken_config_models.SENSOR.unique_indexes
        for slug, sensor_type in (
            ("tinkerforge-sensors", "tinkerforge"),
            ("labnode-sensors", "labnode"),
            ("generic-sensors", "generic"),
        ):
            with self.subTest(slug=slug):
                expected = [
                    index for index in sensor_indexes if (index.filter or {}).get("type") in (None, sensor_type)
                ]
                self.assertEqual(list(COLLECTIONS[slug].unique_indexes), expected)
                self.assertEqual(len(expected), 2)
                # Every index names the documents among which its fields are unique
                self.assertTrue(all(COLLECTIONS[slug].unique_among(index) for index in expected))
        hosts = COLLECTIONS["hosts"]
        self.assertEqual(hosts.unique_indexes, hosts.metadata.unique_indexes)
        self.assertEqual(hosts.form_index, hosts.metadata.unique_indexes[0])
        self.assertTrue(all(hosts.unique_among(index) for index in hosts.unique_indexes))

    def test_sensors_are_the_shared_models_of_the_daemon(self):
        """
        The sensors are the sensors of the shared collection of the daemon, with the channels of the web interface:
        a document the web interface accepts is one the daemon accepts, with the same type.
        """
        host_id = "7e3b0f6c-6f9d-4c8e-9b8a-2a1f5b9d3c11"
        for model, data in (
            (TinkerforgeSensor, tinkerforge_data()),
            (LabnodeSensor, labnode_data()),
            (GenericSensor, generic_data(host_id)),
        ):
            with self.subTest(model=model.__name__):
                sensor = model.model_validate(data)
                self.assertIsInstance(sensor, getattr(kraken_config_models, model.__name__))
                document = sensor.model_dump(by_alias=True)
                self.assertEqual(COLLECTIONS[f"{document['type']}-sensors"].model, model)
                shared = kraken_config_models.SENSOR_ADAPTER.validate_python(document)
                self.assertEqual((shared.id, shared.type), (document["_id"], document["type"]))

    def test_valid_secondary_gpib_addresses(self):
        """The secondary address is either disabled (None or 0, stored as 0) or in the range 0x60 to 0x7E."""
        for sad in (None, 0, 0x60, 0x7E):
            with self.subTest(sad=sad):
                self.assertEqual(HostBaseModel(**gpib_host_data(sad=sad)).sad, sad or 0)

    def test_invalid_secondary_gpib_addresses(self):
        """Secondary addresses outside of the range 0x60 to 0x7E are rejected."""
        for sad in (1, 0x5F, 0x7F):
            with self.subTest(sad=sad), self.assertRaisesRegex(ValidationError, "Invalid secondary address"):
                HostBaseModel(**gpib_host_data(sad=sad))

    def test_defaults(self):
        """Documents get a random id, timestamps and the defaults of the daemon."""
        first, second = SensorHostModel(**host_data()), SensorHostModel(**host_data())
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.node_id, UUID(int=0))
        self.assertTrue(first.enabled)
        self.assertIsNotNone(first.date_created.tzinfo)

    def test_fields_of_the_daemon_are_kept(self):
        """
        The models come from the daemon (kraken-config-models), so a field the daemon added is validated and written
        back instead of being dropped, e.g. the enumeration interval of Tinkerforge hosts.
        """
        self.assertEqual(SensorHostModel(**host_data(enumeration_interval=10)).model_dump()["enumeration_interval"], 10)
        with self.assertRaises(ValidationError):
            SensorHostModel(**host_data(enumeration_interval=0))

    def test_channels_have_a_database_section(self):
        """The web interface adds the database section to the channel models of the daemon."""
        for model in (TinkerforgeChannel, LabnodeChannel, Channel):
            with self.subTest(model=model.__name__):
                self.assertEqual(list(model.model_fields)[-1], "database")
                self.assertTrue(issubclass(model, getattr(kraken_config_models, model.__name__)))
        # and it is not written to the configuration database
        channel = Channel.model_validate({"sid": 0, "topic": "t", "database": {"enabled": True, "label": "T"}})
        self.assertNotIn("database", channel.model_dump())

    def test_new_documents_are_created_and_modified_at_the_same_time(self):
        """date_modified defaults to date_created (as in the daemon), not to a second, slightly later now()."""
        for _ in range(100):
            document = SensorHostModel(**host_data())
            self.assertEqual(document.date_modified, document.date_created)
        created = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
        self.assertEqual(SensorHostModel(**host_data(date_created=created)).date_modified, created)

    def test_tinkerforge_interval_is_given_in_s(self):
        """The interval of a Tinkerforge sensor is a duration in s, stored as uint32 in ms by the devices."""
        self.assertEqual(TinkerforgeChannel(sid=0, interval=0.25, topic="t", unit="K").interval, 0.25)
        with self.assertRaises(ValidationError):
            TinkerforgeChannel(sid=0, interval=4294967.296, topic="t", unit="K")

    def test_a_channel_needs_a_topic_but_may_have_no_unit(self):
        """An empty topic cannot be published to (as in the daemon). The unit is optional, e.g. for a PID output."""
        for model in (TinkerforgeChannel, LabnodeChannel, Channel):
            with self.subTest(model=model.__name__):
                valid = {"sid": 0, "interval": 1, "topic": "t", "timeout": None}
                self.assertEqual(model.model_validate(valid).unit, "")
                with self.assertRaisesRegex(ValidationError, "topic"):
                    model.model_validate(valid | {"topic": "", "unit": "K"})

    def test_drivers_and_functions_must_not_be_empty(self):
        """The driver of a host or a generic sensor and the functions called on a sensor are names, never empty."""
        host_id = "7e3b0f6c-6f9d-4c8e-9b8a-2a1f5b9d3c11"
        for name, create in (
            ("driver", lambda: HostBaseModel(**host_data(driver=""))),
            ("driver", lambda: GenericSensor(**generic_data(host_id, driver=""))),
            ("function", lambda: GenericSensor(**generic_data(host_id, on_read={"function": "", "timeout": 1}))),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValidationError, name):
                create()


class DescribeModelTests(SimpleTestCase):
    """The form descriptors of the collections."""

    def test_host(self):
        """Scalar fields, unions, nullable fields, read-only fields and annotations."""
        descriptor = describe_model(SensorHostModel)
        self.assertEqual(descriptor["widget"], "fieldset")
        self.assertEqual(
            field(descriptor, "port"),
            {
                "name": "port",
                "title": "Port",
                "description": None,
                "type": "integer",
                "widget": "integer",
                "required": False,
                "nullable": True,
                "read_only": False,
                "has_default": True,
                "default": None,
                "constraints": {"minimum": 1, "maximum": 65535},
            },
        )
        board = field(descriptor, "board")
        self.assertEqual(
            (board["type"], board["types"], board["widget"]), ("union", ["integer", "string"], "int-or-string")
        )
        pad = field(descriptor, "pad")
        self.assertTrue(pad["nullable"])
        self.assertEqual(pad["constraints"], {"minimum": 0, "maximum": 30})
        # Each driver requires the fields of its address and does not use the others
        by_driver = field(descriptor, "driver")["by_value"]
        self.assertEqual(by_driver["linux-gpib"], {"required": ["board", "pad"], "unused": ["hostname", "port"]})
        self.assertEqual(by_driver["labnode"], {"required": ["hostname", "port"], "unused": ["pad", "board", "sad"]})
        node_id = field(descriptor, "node_id")
        self.assertEqual((node_id["widget"], node_id["hint"]), ("uuid", "kraken-node-id"))
        self.assertEqual(node_id["default"], "00000000-0000-0000-0000-000000000000")
        self.assertEqual(field(descriptor, "date_created")["widget"], "datetime")
        self.assertEqual(field(descriptor, "enabled")["widget"], "checkbox")
        for name in ("id", "date_created", "date_modified"):
            self.assertTrue(field(descriptor, name)["read_only"])
        self.assertFalse(field(descriptor, "label")["read_only"])

    def test_tinkerforge(self):
        """
        The channels are a list of fieldsets told apart by their sid, the functions called on connect a list of
        fieldsets. The id and the type are set by the server.
        """
        descriptor = describe_model(TinkerforgeSensor)
        channels = field(descriptor, "channels")
        self.assertEqual((channels["widget"], channels["key"]), ("list", "sid"))
        self.assertEqual(channels["items"]["widget"], "fieldset")
        self.assertEqual(field(channels["items"], "sid")["widget"], "integer")
        self.assertEqual(field(channels["items"], "interval")["constraints"]["maximum"], (2**32 - 1) / 1000)
        for name in ("id", "type"):
            self.assertTrue(field(descriptor, name)["read_only"])
        on_connect = field(descriptor, "on_connect")
        self.assertEqual((on_connect["widget"], on_connect["default"], on_connect["nullable"]), ("list", [], False))
        function_call = on_connect["items"]
        self.assertEqual(function_call["title"], "FunctionCall")
        self.assertEqual(field(function_call, "args")["widget"], "json")
        self.assertEqual(field(function_call, "kwargs")["type"], "object")
        self.assertEqual(field(function_call, "kwargs")["widget"], "json")

    def test_generic(self):
        """The host is a reference to the hosts collection, nested models are titled by the field name."""
        descriptor = describe_model(GenericSensor)
        self.assertEqual(field(descriptor, "channels")["key"], "sid")
        # A generic sensor is read as a whole: its channels have no interval of their own
        names = [item["name"] for item in field(descriptor, "channels")["items"]["fields"]]
        self.assertNotIn("interval", names)
        self.assertIn("database", names)
        host = field(descriptor, "host")
        self.assertEqual((host["widget"], host["reference"]), ("reference", "hosts"))
        on_read = field(descriptor, "on_read")
        self.assertEqual((on_read["title"], on_read["widget"], on_read["required"]), ("On Read", "fieldset", True))
        # The docstring of the nested model is not the help text of the field; the form names the model instead
        self.assertEqual((on_read["description"], on_read["model"]), (None, "FunctionCall"))
        self.assertIsNone(field(descriptor, "on_connect")["items"]["description"])

    def test_nested_model_description(self):
        """A field of a nested model has its own description only, also if optional, and names the model."""

        class Inner(BaseModel):
            """A docstring for developers."""

            value: int = 0

        class Outer(BaseModel):
            """The outer model."""

            plain: Inner
            described: Inner = Field(description="Help for the users")
            optional: Inner | None = None

        descriptor = describe_model(Outer)
        self.assertEqual(
            [
                (field(descriptor, name)["description"], field(descriptor, name)["model"])
                for name in ("plain", "described")
            ],
            [(None, "Inner"), ("Help for the users", "Inner")],
        )
        optional = field(descriptor, "optional")
        self.assertEqual((optional["description"], optional["model"], optional["nullable"]), (None, "Inner", True))

    def test_all_models(self):
        """Every collection can be described."""
        for spec in COLLECTIONS.values():
            with self.subTest(slug=spec.slug):
                self.assertEqual(describe_model(spec.model)["widget"], "fieldset")


class Choice(BaseModel):
    """A model with features not used by the daemon models (yet)."""

    mode: Literal["a", "b"]
    number_or_flag: int | bool
    nested_or_number: TinkerforgeChannel | int | None = None
    by_name: dict[str, TinkerforgeChannel] = {}
    only_none_list: list[None] = []
    any_value: object = None


class DescribeJsonSchemaTests(SimpleTestCase):
    """Schema features not used by the daemon models."""

    def test_other_features(self):
        """Enums, other unions, list[None] and untyped values."""
        descriptor = describe_json_schema(Choice.model_json_schema())
        self.assertEqual(field(descriptor, "mode")["widget"], "select")
        self.assertEqual(field(descriptor, "mode")["choices"], ["a", "b"])
        self.assertEqual(field(descriptor, "number_or_flag")["widget"], "json")
        self.assertEqual(field(descriptor, "number_or_flag")["types"], ["integer", "boolean"])
        nested = field(descriptor, "nested_or_number")
        self.assertEqual((nested["type"], nested["widget"], nested["nullable"]), ("any", "json", True))
        only_none = field(descriptor, "only_none_list")
        self.assertEqual((only_none["widget"], only_none["items"]["widget"]), ("list", "json"))
        self.assertEqual(field(descriptor, "any_value")["type"], "any")
        by_name = field(descriptor, "by_name")
        self.assertEqual((by_name["widget"], by_name["values"]["widget"]), ("keyed-map", "fieldset"))

    def test_hand_written_schema(self):
        """oneOf, references with keywords next to them, enums without type, unknown formats and untitled values."""
        schema = {
            "$defs": {"Alias": {"$ref": "#/$defs/Target"}, "Target": {"type": "string", "title": "Target"}},
            "type": "object",
            "properties": {
                "one": {"oneOf": [{"type": "null"}, {"$ref": "#/$defs/Alias", "description": "Next to $ref"}]},
                "color": {"enum": ["red", "green"]},
                "mail": {"type": "string", "format": "email", "maxLength": 50},
                "items": {"type": "array"},
                "map": {"type": "object"},
            },
        }
        descriptor = describe_json_schema(schema)
        self.assertEqual(descriptor["title"], "")
        one = field(descriptor, "one")
        self.assertEqual((one["title"], one["description"], one["nullable"]), ("One", "Next to $ref", True))
        self.assertEqual((one["widget"], one["required"]), ("text", False))
        self.assertEqual((field(descriptor, "color")["type"], field(descriptor, "color")["widget"]), ("any", "select"))
        self.assertEqual(field(descriptor, "mail")["widget"], "text")
        self.assertEqual(field(descriptor, "mail")["constraints"], {"maxLength": 50})
        self.assertEqual((field(descriptor, "items")["type"], field(descriptor, "items")["widget"]), ("array", "json"))
        self.assertEqual((field(descriptor, "map")["type"], field(descriptor, "map")["widget"]), ("object", "json"))

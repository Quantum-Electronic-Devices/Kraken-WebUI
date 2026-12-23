"""
The data models of the sensor configuration database of the Kraken sensor daemon.

The models of the daemon come from the package ``kraken-config-models`` (:mod:`kraken_config_models`), which the sensor
daemon (LabKraken) publishes as plain pydantic models, without beanie or motor. The web interface validates the
documents with them before writing them to the database, so it accepts the same fields, types, defaults, constraints
and validators as the daemon. The version of the package is pinned to a release of the daemon in ``pyproject.toml``.

This module re-exports the models of the package and adds what only the web interface needs:

 * Every channel of a sensor has a ``database`` section (:class:`DatabaseConfigModel`). It is the row of the channel in
   the sensor data database (see :mod:`configdb.datadb`) and is not stored in the configuration database. The channel
   models are subclasses of the channels of the package with this field, the sensor models are the sensors of the
   package with these channels.
 * The :data:`COLLECTIONS` registry with the slugs used by the API and the texts of the user interface. The collection
   names and unique indexes are taken from the metadata of the package.

All sensors are documents of the shared collection ``Sensor``, told apart by their ``type``. The API keeps one slug per
type: the sensors of a type are the documents of the collection that match the ``filter`` of its
:class:`CollectionSpec`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import kraken_config_models as daemon
from kraken_config_models import (
    BaseDocument,
    CollectionMetadata,
    DeviceDocument,
    FunctionCall,
    HostBaseModel,
    SensorBase,
    SensorHostModel,
    TimeStampedDocument,
    UniqueIndex,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

__all__ = [
    "BaseDocument",
    "COLLECTIONS",
    "Channel",
    "CollectionSpec",
    "DatabaseConfigModel",
    "DeviceDocument",
    "FunctionCall",
    "GenericSensor",
    "HostBaseModel",
    "LabnodeChannel",
    "LabnodeSensor",
    "SensorBase",
    "SensorHostModel",
    "TimeStampedDocument",
    "TinkerforgeChannel",
    "TinkerforgeSensor",
    "database_field",
]


class DatabaseConfigModel(BaseModel):
    """
    Whether the data of a channel is stored in the sensor data database: its row in the table ``sensors``, see
    :mod:`configdb.datadb`. Not a part of the daemon models.
    """

    enabled: bool = Field(
        default=False,
        title="Store data in database",
        description="The data of this channel is stored in the sensor data database. The sensor is read either way.",
    )
    label: str = Field(
        title="Database label",
        description="The name of the channel in the database.",
    )

    @field_validator("label", mode="before")
    @classmethod
    def strip_label(cls, field_value: object) -> object:
        """Strip the label."""
        return field_value.strip() if isinstance(field_value, str) else field_value

    @field_validator("label")
    @classmethod
    def require_label(cls, field_value: str, info: ValidationInfo) -> str:
        """
        Storing the data needs a label. A new row has an empty one, so that a section read from the API can be sent
        back unchanged; the editor requires a label as soon as the section is edited.
        """
        if not field_value and info.data.get("enabled"):
            raise ValueError("A label is required to store the data.")
        return field_value


def database_field() -> Any:
    """
    Return the field of the ``database`` section of a channel. It is excluded from the dump, so that it is not stored
    in the configuration database. Without it, the row of the channel is kept as it is; the default is the state of a
    new row, without validation, as its label is empty.
    """
    return Field(
        default_factory=lambda: DatabaseConfigModel.model_construct(enabled=False, label=""),
        exclude=True,
        title="Database",
        description="Storage backend",
    )


# The subclasses below keep the names and docstrings of the daemon models: the JSON schema, and therefore the forms and
# the API, use the class name as title and the docstring as description. The added fields come after the fields of the
# daemon.


class Channel(daemon.Channel):
    """A channel of a sensor: one of the readings of the sensor, published on its own topic."""

    database: DatabaseConfigModel = database_field()


class TinkerforgeChannel(daemon.TinkerforgeChannel):
    """A channel of a sensor made by Tinkerforge GmbH."""

    database: DatabaseConfigModel = database_field()


class LabnodeChannel(daemon.LabnodeChannel):
    """A channel of a LabNode."""

    database: DatabaseConfigModel = database_field()


# The id of a sensor is stored as ``_id``. The errors name it ``id``, like the API.
_SENSOR_CONFIG = ConfigDict(loc_by_alias=False)


class TinkerforgeSensor(daemon.TinkerforgeSensor[TinkerforgeChannel]):
    """A sensor made by Tinkerforge GmbH, called a bricklet, identified by its uid."""

    model_config = _SENSOR_CONFIG


class LabnodeSensor(daemon.LabnodeSensor[LabnodeChannel]):
    """A LabNode, identified by its serial number."""

    model_config = _SENSOR_CONFIG


class GenericSensor(daemon.GenericSensor[Channel]):
    """A sensor driven by a generic driver, e.g. a GPIB or SCPI device, connected to a host."""

    model_config = _SENSOR_CONFIG


@dataclass(frozen=True)
class CollectionSpec:  # pylint: disable=too-many-instance-attributes  # A plain record
    """
    A collection of the configuration database.

    Parameters
    ----------
    slug: str
        The name used in the URLs of the API.
    metadata: CollectionMetadata
        The collection metadata of the daemon (:mod:`kraken_config_models`): the name of the MongoDB collection and its
        unique indexes.
    model: type[DeviceDocument]
        The pydantic model of the documents.
    label: str
        A human readable name.
    item: str
        The human readable name of one document, as used in a sentence, e.g. "New Tinkerforge sensor".
    description: str
        A short explanation shown in the user interface.
    among: Mapping
        By the fields of a unique index: a human readable name of the documents among which they are unique, e.g.
        "enabled hosts".
    id_from_device: bool
        True if the daemon finds the document of a device by its id, i.e. the id is the uuid of the device and is given
        when the document is created.
    filter: Mapping
        The field values that select the documents of this spec in the MongoDB collection, e.g. ``{"type": "generic"}``
        for the generic sensors of the shared collection. They are set by the server and cannot be changed. Empty, if
        all documents of the collection belong to the spec.
    """

    slug: str
    metadata: CollectionMetadata
    model: type[DeviceDocument]
    label: str
    item: str
    description: str
    among: Mapping[tuple[str, ...], str] = field(default_factory=dict)
    id_from_device: bool = False
    filter: Mapping[str, Any] = field(default_factory=dict)

    @property
    def collection(self) -> str:
        """The name of the MongoDB collection."""
        return self.metadata.name

    @property
    def unique_indexes(self) -> tuple[UniqueIndex, ...]:
        """
        The unique indexes of the collection, that the daemon creates, which apply to the documents of this spec: an
        index of the documents of another type is left out.
        """
        return tuple(
            index
            for index in self.metadata.unique_indexes
            if all((index.filter or {}).get(key, value) == value for key, value in self.filter.items())
        )

    def unique_among(self, index: UniqueIndex) -> str:
        """The human readable name of the documents among which the fields of the index are unique."""
        return self.among.get(index.fields, "")

    @property
    def form_index(self) -> UniqueIndex | None:
        """The unique index of top level fields, which the form marks as unique. None if there is none."""
        return next((index for index in self.unique_indexes if not any("." in name for name in index.fields)), None)


# The topic of a channel is unique among the enabled sensors of all types
_TOPICS: dict[tuple[str, ...], str] = {("channels.topic",): "enabled sensors"}

COLLECTIONS: dict[str, CollectionSpec] = {
    spec.slug: spec
    for spec in (
        CollectionSpec(
            slug="hosts",
            metadata=daemon.SENSOR_HOST,
            model=SensorHostModel,
            label="Sensor hosts",
            item="sensor host",
            description="Hosts connected by Ethernet or GPIB, e.g. SCPI devices, that generic sensors are attached to.",
            # The daemon only requires enabled hosts to have a unique address: the hostname of a device may change, so a
            # disabled (old) host may keep the hostname and port that a new host uses.
            among={("hostname", "port"): "enabled hosts", ("board", "pad", "sad"): "enabled Linux-GPIB hosts"},
        ),
        CollectionSpec(
            slug="generic-sensors",
            metadata=daemon.SENSOR,
            model=GenericSensor,
            label="Generic sensors",
            item="generic sensor",
            description="GPIB and SCPI instruments, read out through a sensor host. Each value read is a channel.",
            among=_TOPICS | {("host",): "generic sensors"},
            filter={"type": "generic"},
        ),
        CollectionSpec(
            slug="tinkerforge-sensors",
            metadata=daemon.SENSOR,
            model=TinkerforgeSensor,
            label="Tinkerforge sensors",
            item="Tinkerforge sensor",
            description="Tinkerforge bricklets, identified by their uid. Each channel (sid) is configured separately.",
            among=_TOPICS | {("uid",): "Tinkerforge sensors"},
            filter={"type": "tinkerforge"},
        ),
        CollectionSpec(
            slug="labnode-sensors",
            metadata=daemon.SENSOR,
            model=LabnodeSensor,
            label="LabNode sensors",
            item="LabNode sensor",
            description="LabNode devices, identified by their uid. Each channel (sid) is configured separately.",
            among=_TOPICS | {("uid",): "LabNode sensors"},
            id_from_device=True,  # The daemon finds the config of a LabNode by the uuid of the LabNode
            filter={"type": "labnode"},
        ),
    )
}

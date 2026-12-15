"""
The data models of the sensor configuration database of the Kraken sensor daemon.

The models of the daemon come from the package ``kraken-config-models`` (:mod:`kraken_config_models`), which the sensor
daemon (LabKraken) publishes as plain pydantic models, without beanie or motor. The web interface validates the
documents with them before writing them to the database, so it accepts the same fields, types, defaults, constraints
and validators as the daemon. The version of the package is pinned to a release of the daemon in ``pyproject.toml``.

This module re-exports the models of the package and adds what only the web interface needs:

 * Every channel has a ``database`` section (:class:`DatabaseConfigModel`): the channels of Tinkerforge and LabNode
   sensors in ``config``, generic sensors (a single channel, sid 0) at the top level. It is the row of the channel in
   the sensor data database (see :mod:`configdb.datadb`) and is not stored in the configuration database. The channel
   models and the sensor models that contain them are subclasses of the models of the package with this field.
 * The :data:`COLLECTIONS` registry with the slugs used by the API and the texts of the user interface. The collection
   names and unique indexes of the sensors are taken from the metadata of the package.
"""

from dataclasses import dataclass
from typing import Any

import kraken_config_models as daemon
from kraken_config_models import (
    BaseDocument,
    DeviceDocument,
    FunctionCall,
    HostBaseModel,
    SensorHostModel,
    TimeStampedDocument,
)
from pydantic import BaseModel, Field, ValidationInfo, field_validator

__all__ = [
    "BaseDocument",
    "COLLECTIONS",
    "CollectionSpec",
    "DatabaseConfigModel",
    "DeviceDocument",
    "FunctionCall",
    "GenericSensorModel",
    "HostBaseModel",
    "LabnodeSensorConfigModel",
    "LabnodeSensorModel",
    "SensorHostModel",
    "TimeStampedDocument",
    "TinkerforgeSensorConfigModel",
    "TinkerforgeSensorModel",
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
# daemon, overridden fields keep their position.


class TinkerforgeSensorConfigModel(daemon.TinkerforgeSensorConfigModel):
    """
    The configuration of a sensor made by Tinkerforge GmbH.
    """

    database: DatabaseConfigModel = database_field()


class TinkerforgeSensorModel(daemon.TinkerforgeSensorModel):
    """
    The configuration of a sensor node, which is called a stack by Tinkerforge.
    """

    # The channels with the database section. dict is invariant, but pydantic validates the values as the subclass.
    config: dict[str, TinkerforgeSensorConfigModel]  # type: ignore[assignment]  # bson does not allow int keys


class LabnodeSensorConfigModel(daemon.LabnodeSensorConfigModel):
    """
    The configuration of a LabNode sensor.
    """

    database: DatabaseConfigModel = database_field()


class LabnodeSensorModel(daemon.LabnodeSensorModel):
    """Labnode driver config"""

    # The channels with the database section. dict is invariant, but pydantic validates the values as the subclass.
    config: dict[str, LabnodeSensorConfigModel]  # type: ignore[assignment]  # bson does not allow int keys


class GenericSensorModel(daemon.GenericSensorModel):
    """Generic driver config. Used by the GPIB/SCPI devices."""

    database: DatabaseConfigModel = database_field()


@dataclass(frozen=True)
class CollectionSpec:  # pylint: disable=too-many-instance-attributes  # A plain record
    """
    A collection of the configuration database.

    Parameters
    ----------
    slug: str
        The name used in the URLs of the API.
    collection: str
        The name of the MongoDB collection (``name`` of the collection metadata of :mod:`kraken_config_models`).
    model: type[DeviceDocument]
        The pydantic model of the documents.
    label: str
        A human readable name.
    item: str
        The human readable name of one document, as used in a sentence, e.g. "New Tinkerforge sensor".
    description: str
        A short explanation shown in the user interface.
    unique_fields: tuple[str, ...]
        The fields of the unique index of the collection (``Settings.indexes`` of the daemon model), or of a uniqueness
        that only the web interface enforces (see ``unique_filter``).
    unique_filter: dict or None
        None if the unique fields are unique among all documents. Otherwise the field values (an equality match) of
        the documents among which they are unique. Documents that do not match the filter are not checked.
    unique_among: str
        A human readable name of the documents that match ``unique_filter``, e.g. "enabled hosts".
    id_from_device: bool
        True if the daemon finds the document of a device by its id, i.e. the id is the uuid of the device and is given
        when the document is created.
    """

    slug: str
    collection: str
    model: type[DeviceDocument]
    label: str
    item: str
    description: str
    unique_fields: tuple[str, ...] = ()
    unique_filter: dict[str, Any] | None = None
    unique_among: str = ""
    id_from_device: bool = False


COLLECTIONS: dict[str, CollectionSpec] = {
    spec.slug: spec
    for spec in (
        CollectionSpec(
            slug="hosts",
            collection=daemon.SENSOR_HOST.name,
            model=SensorHostModel,
            label="Sensor hosts",
            item="sensor host",
            description="Ethernet connected hosts, e.g. GPIB or SCPI gateways, that generic sensors are attached to.",
            # The sensor daemon declares no index on the hosts. The hostname of a device may change, so a disabled
            # (old) host may keep the hostname and port that a new host uses. Only enabled hosts must be unique.
            unique_fields=("hostname", "port"),
            unique_filter={"enabled": True},
            unique_among="enabled hosts",
        ),
        CollectionSpec(
            slug="generic-sensors",
            collection=daemon.GENERIC_SENSOR.name,
            model=GenericSensorModel,
            label="Generic sensors",
            item="generic sensor",
            description="GPIB and SCPI instruments, read out through a sensor host.",
            unique_fields=daemon.GENERIC_SENSOR.unique_fields,
        ),
        CollectionSpec(
            slug="tinkerforge-sensors",
            collection=daemon.TINKERFORGE_SENSOR.name,
            model=TinkerforgeSensorModel,
            label="Tinkerforge sensors",
            item="Tinkerforge sensor",
            description="Tinkerforge bricklets, identified by their uid. Each sensor (sid) is configured separately.",
            unique_fields=daemon.TINKERFORGE_SENSOR.unique_fields,
        ),
        CollectionSpec(
            slug="labnode-sensors",
            collection=daemon.LABNODE_SENSOR.name,
            model=LabnodeSensorModel,
            label="LabNode sensors",
            item="LabNode sensor",
            description="LabNode devices, identified by their uid. Each sensor id (sid) is configured separately.",
            unique_fields=daemon.LABNODE_SENSOR.unique_fields,
            id_from_device=True,  # The daemon finds the config of a LabNode by the uuid of the LabNode
        ),
    )
}

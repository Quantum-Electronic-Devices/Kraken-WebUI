"""
The data models of the sensor configuration database of the Kraken sensor daemon.

The models are a copy of ``database/models.py`` of the Kraken sensor daemon (LabKraken), converted from beanie documents
to plain pydantic v2 models, so that the web interface does not depend on beanie or motor. Keep the models in sync with
the daemon. The differences to the original are:

 * ``beanie.Document`` is replaced by ``pydantic.BaseModel``. The collection names and unique indexes, defined in the
   ``Settings`` classes of the daemon, are kept in the :data:`COLLECTIONS` registry instead.
 * ``unit: PydanticObjectId | str`` is replaced by ``unit: str``.
 * The ``execute()`` method of :class:`FunctionCall` is omitted, the web interface does not talk to sensors.
 * Every channel has a ``database`` section (:class:`DatabaseConfigModel`): the channels of Tinkerforge and LabNode
   sensors in ``config``, generic sensors (a single channel, sid 0) at the top level. It is the row of the channel in
   the sensor data database (see :mod:`configdb.datadb`) and is not stored in the configuration database.

Everything else (field names, types, defaults, constraints and validators) is identical, because the web interface
validates the documents with these models before writing them to the database.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationInfo, field_validator


class FunctionCall(BaseModel):
    """
    Abstracted function call that can be called on a sensor.
    """

    function: str = Field(min_length=1)
    args: list | None = []
    kwargs: dict | None = {}
    timeout: float | None = Field(ge=0)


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


class HostBaseModel(BaseModel):
    """
    The base model all network hosts must implement.
    """

    hostname: int | str
    port: int = Field(ge=1, le=65535)
    pad: int | None = Field(ge=0, le=30)
    sad: int | None = None  # Validator below
    driver: str = Field(min_length=1)
    node_id: UUID | None = UUID("{00000000-0000-0000-0000-000000000000}")
    reconnect_interval: float | None = Field(ge=0)

    @field_validator("sad")
    @classmethod
    def validate_sad(cls, field_value: int | None) -> int | None:
        """Make sure that the secondary address is either 0 or between 96 and 126. 0 means disabled."""
        if field_value is None or field_value == 0 or 0x60 <= field_value <= 0x7E:
            return field_value
        raise ValueError("Invalid secondary address. Address must either be 0 or in the range (0x60, 0x7E)")


class BaseDocument(BaseModel):
    """The base model used by all database entries. It makes sure that the id is a universally/globally unique id"""

    id: UUID = Field(default_factory=uuid4)


class TimeStampedDocument(BaseDocument):
    """
    A base class that implements a minimal audit trail by recording the
    creation date and the date of the last change.
    """

    date_created: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # A new document has not been modified yet, so both dates are the same instant. Two calls of datetime.now() would
    # differ by a few microseconds. The factory gets the validated fields declared before date_modified.
    date_modified: datetime = Field(default_factory=lambda data: data["date_created"])


class DeviceDocument(TimeStampedDocument):
    """The database base model used by device drivers."""

    enabled: bool = True
    label: str | None
    description: str | None = ""


class SensorHostModel(DeviceDocument, HostBaseModel):
    """
    An ethernet connected sensor host (inherited from the HostBaseModel).
    """


class TinkerforgeSensorConfigModel(BaseModel):
    """
    The configuration of a sensor made by Tinkerforge GmbH.
    """

    # The callback period in s. The devices store it as uint32 in ms.
    interval: float = Field(ge=0, le=(2**32 - 1) / 1000)
    trigger_only_on_change: bool | None = True
    description: str | None = ""
    topic: str = Field(min_length=1)
    unit: str = ""
    database: DatabaseConfigModel = database_field()


class TinkerforgeSensorModel(DeviceDocument):
    """
    The configuration of a sensor node, which is called a stack by Tinkerforge.
    """

    uid: int
    config: dict[str, TinkerforgeSensorConfigModel]  # bson does not allow int keys
    on_connect: list[FunctionCall] | list[None] = []


class LabnodeSensorConfigModel(BaseModel):
    """
    The configuration of a LabNode sensor.
    """

    interval: int = Field(ge=0, le=2**32 - 1)
    description: str | None = ""
    topic: str = Field(min_length=1)
    unit: str = ""
    timeout: float | None = Field(ge=0)
    database: DatabaseConfigModel = database_field()


class LabnodeSensorModel(DeviceDocument):
    """Labnode driver config"""

    uid: int
    config: dict[str, LabnodeSensorConfigModel]  # bson does not allow int keys
    on_connect: list[FunctionCall] | list[None] = []


class GenericSensorModel(DeviceDocument):
    """Generic driver config. Used by the GPIB/SCPI devices."""

    host: UUID
    driver: str = Field(min_length=1)
    interval: float = Field(ge=0)
    on_connect: list[FunctionCall] | list[None] = []
    on_read: FunctionCall
    on_after_read: list[FunctionCall] | list[None]
    on_disconnect: list[FunctionCall] | list[None] = []
    topic: str = Field(min_length=1)
    unit: str = ""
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
        The name of the MongoDB collection (``Settings.name`` of the daemon model).
    model: type[DeviceDocument]
        The pydantic model of the documents.
    label: str
        A human readable name.
    item: str
        The human readable name of one document, as used in a sentence, e.g. "New Tinkerforge sensor".
    description: str
        A short explanation shown in the user interface.
    unique_fields: tuple[str, ...]
        The fields of the unique index of the collection (``Settings.indexes`` of the daemon model).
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
    id_from_device: bool = False


COLLECTIONS: dict[str, CollectionSpec] = {
    spec.slug: spec
    for spec in (
        CollectionSpec(
            slug="hosts",
            collection="SensorHost",
            model=SensorHostModel,
            label="Sensor hosts",
            item="sensor host",
            description="Ethernet connected hosts, e.g. GPIB or SCPI gateways, that generic sensors are attached to.",
            unique_fields=("hostname", "port"),
        ),
        CollectionSpec(
            slug="generic-sensors",
            collection="GenericSensor",
            model=GenericSensorModel,
            label="Generic sensors",
            item="generic sensor",
            description="GPIB and SCPI instruments, read out through a sensor host.",
            unique_fields=("host",),
        ),
        CollectionSpec(
            slug="tinkerforge-sensors",
            collection="TinkerforgeSensor",
            model=TinkerforgeSensorModel,
            label="Tinkerforge sensors",
            item="Tinkerforge sensor",
            description="Tinkerforge bricklets, identified by their uid. Each sensor (sid) is configured separately.",
            unique_fields=("uid",),
        ),
        CollectionSpec(
            slug="labnode-sensors",
            collection="LabnodeSensor",
            model=LabnodeSensorModel,
            label="LabNode sensors",
            item="LabNode sensor",
            description="LabNode devices, identified by their uid. Each sensor id (sid) is configured separately.",
            unique_fields=("uid",),
            id_from_device=True,  # The daemon finds the config of a LabNode by the uuid of the LabNode
        ),
    )
}

"""Tests of the fields the models do not know: typos are refused, the fields of other programs are kept."""

from uuid import uuid4

from django.test import SimpleTestCase

from configdb.repository import ValidationFailed

from .fixtures import make_repository, tinkerforge_data


class UnknownFieldTests(SimpleTestCase):
    """Unknown fields in the data of a sensor to be written."""

    def setUp(self):
        self.repository = make_repository()

    def test_unknown_fields_are_refused(self):
        """A field the model does not know is refused with its location at any depth. Nothing is saved."""
        call = {"function": "set_status_led_config", "kwargs": {"any": 1}, "timeout": 1}
        channel = {"sid": 0, "topic": "sensors/t", "interval": 1}
        cases = (
            ({"lable": "Lab"}, ["lable"]),
            ({"_id": str(uuid4())}, ["_id"]),  # the name of the id in the database
            ({"on_connect": [call | {"tmeout": 1}]}, ["on_connect", 0, "tmeout"]),
            ({"channels": [channel, channel | {"sid": 1, "topic": "t", "unti": "K"}]}, ["channels", 1, "unti"]),
        )
        bricklet = self.repository.create("tinkerforge-sensors", tinkerforge_data(on_connect=[call]))
        for data, loc in cases:
            for save in (
                lambda data=data: self.repository.create("tinkerforge-sensors", tinkerforge_data(**data)),
                lambda data=data: self.repository.update(
                    "tinkerforge-sensors", bricklet["id"], tinkerforge_data(**data)
                ),
                lambda data=data: self.repository.update("tinkerforge-sensors", bricklet["id"], data, partial=True),
            ):
                with self.subTest(loc=loc), self.assertRaises(ValidationFailed) as context:
                    save()
                self.assertEqual([error["loc"] for error in context.exception.errors], [loc])
        self.assertEqual(len(self.repository.list("tinkerforge-sensors")), 1)
        self.assertEqual(self.repository.get("tinkerforge-sensors", bricklet["id"]), bricklet)
        # A document as returned by the API is accepted, with the fields the server adds
        self.repository.update("tinkerforge-sensors", bricklet["id"], bricklet | {"_invalid": []})

    def test_fields_of_other_programs_are_accepted(self):
        """An invalid document is returned as stored: it can be repaired without removing the fields of others."""
        bricklet = self.repository.create("tinkerforge-sensors", tinkerforge_data())
        collection = self.repository.database["Sensor"]
        collection.update_one({}, {"$set": {"uid": -1, "retention": 30, "channels.0.colour": "red"}})
        document = self.repository.get("tinkerforge-sensors", bricklet["id"])
        with self.assertRaises(ValidationFailed) as context:
            self.repository.update("tinkerforge-sensors", bricklet["id"], document)
        self.assertEqual([error["loc"] for error in context.exception.errors], [["uid"]])
        document["uid"] = 5
        shared = document["channels"] + document["channels"]
        with self.assertRaises(ValidationFailed) as context:  # the other checks still apply
            self.repository.update("tinkerforge-sensors", bricklet["id"], document | {"channels": shared})
        self.assertEqual([error["loc"] for error in context.exception.errors], [["channels"]])
        self.repository.update("tinkerforge-sensors", bricklet["id"], document)
        stored = collection.find_one()
        self.assertEqual((stored["uid"], stored["retention"], stored["channels"][0]["colour"]), (5, 30, "red"))
        with self.assertRaises(ValidationFailed):  # the field of a channel is unknown in the sensor
            self.repository.update("tinkerforge-sensors", bricklet["id"], {"colour": "red"}, partial=True)

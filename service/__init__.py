"""
The admin settings of the web interface.

Administrators (superusers) can override the connection settings of the sensor configuration database and of the
MQTT broker, and manage the user accounts. Settings given explicitly in the environment always win and cannot be
changed here, see :mod:`service.effective`.
"""

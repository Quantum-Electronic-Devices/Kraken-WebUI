"""
The admin settings of the web interface.

Administrators (superusers) can override the settings of the sensor configuration database, the sensor data database,
the MQTT broker, the SMTP server and the web interface itself, and manage the user accounts. Settings given explicitly
in the environment always win and cannot be changed here, see :mod:`service.effective`.
"""

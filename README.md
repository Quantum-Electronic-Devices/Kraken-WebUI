[![CI workflow](https://img.shields.io/github/actions/workflow/status/Quantum-Electronic-Devices/kraken-webui/ci.yml?branch=master&label=ci&logo=github)](../../actions?workflow=ci)
[![code style](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
[![License: GPL v3](https://img.shields.io/badge/License-GPL%20v3-blue.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?style=flat&logo=docker&logoColor=white)](../../pkgs/container/kraken-webui)

# Kraken-WebUI

A web interface for the [LabKraken sensor daemon](https://github.com/PatrickBaus/sensorDaemon).

![The topology page: Kraken nodes, the hosts they serve, the sensors and their MQTT channels with live values](docs/topology.png)

<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->

## Contents

- [Features](#features)
- [Deployment](#deployment)
- [Configuration](#configuration)
- [Development](#development)
- [License](#license)

<!-- END doctoc -->

## Features

- **Configuration editor**: edit the sensor hosts and sensors (generic SCPI/GPIB devices, Tinkerforge bricks and
  bricklets, LabNodes) in the MongoDB configuration database of the daemon. The forms are generated from the database
  models of the daemon, so the editor validates what the daemon validates. The daemon applies changes immediately.
  Changes made by others show up live, and nobody overwrites a newer version of a document.
- **Topology**: which Kraken node serves which hosts, the sensors attached to them and their MQTT channels with the
  latest values, and the logs of the nodes.
- **Live data**: plots of the measurements the daemon publishes to the MQTT broker, with a short history per channel.
- **Sensor data database**: choose per channel whether its data is stored in the PostgreSQL database, and its label.
- **User accounts** with three roles: _viewer_ (read-only), _editor_ (may change the sensor configuration) and
  _admin_ (may also change the connection settings and the user accounts). Users sign in with their username or email
  address and can reset a forgotten password by email.
- **Admin settings**: change the connections to the databases, the MQTT broker and the SMTP server without a restart.
- **Backup**: admins download the sensor configuration (MongoDB) and the table `sensors` (PostgreSQL) and restore
  them, after a preview of the changes. Restoring the configuration needs a MongoDB replica set. The files can be
  restored without the web interface as well:

  ```sh
  tar -xzf kraken-config-<time>.tar.gz -C dump && mongorestore --drop --nsInclude='sensor_config.*' dump
  gunzip -c kraken-sensors-<time>.sql.gz | psql -v ON_ERROR_STOP=1 -d sensors
  ```

  The web interface signs the files with `DJANGO_SECRET_KEY` and restores only files it signed.

The web interface is a Django application served by [uvicorn](https://www.uvicorn.org/) as a single process. Its own
SQLite database holds the user accounts, the sessions and the admin settings.

## Deployment

The web interface needs the MongoDB configuration database and the MQTT broker of the daemon. MongoDB must be a
replica set, as for the daemon; with a standalone server, the changes of others only show after a reload. The
PostgreSQL sensor data database and an SMTP server are optional.

All settings are environment variables, see [Configuration](#configuration).

### Docker

1. Create a directory with this `docker-compose.yml`:

   ```yaml
   services:
     kraken-webui:
       image: ghcr.io/quantum-electronic-devices/kraken-webui:latest
       restart: unless-stopped
       env_file: .env
       ports:
         - "127.0.0.1:8000:8000"
       volumes:
         - kraken-webui-data:/data

   volumes:
     kraken-webui-data:
   ```

2. Save the following as `.env` next to it and fill in the values. Generate the secret key with
   `python3 -c "import secrets; print(secrets.token_urlsafe(50))"`. `localhost` is the container itself. All other
   settings, with their defaults, are in [`.env.example`](.env.example) and under [Configuration](#configuration).

   ```dotenv
   # Signs the sessions
   DJANGO_SECRET_KEY=
   # MongoDB of the sensor daemon
   CONFIG_DATABASE_HOST=mongodb://kraken:password@mongodb.example.com:27017
   # PostgreSQL with the sensor data
   DATABASE_HOST=postgres://kraken-webui:password@postgres.example.com:5432/sensors
   # MQTT broker
   MQTT_HOST=mqtt.example.com
   # Email: server and sender
   SMTP_HOST=smtp+tls://mail.example.com
   SMTP_FROM=Kraken <kraken@example.com>
   # The address of the web interface, for the links in emails
   KRAKEN_BASE_URL=https://kraken.example.com
   ```

3. Start the container. It applies the database migrations at every start:

   ```bash
   docker compose up -d
   ```

4. Create the first admin:

   ```bash
   docker compose exec kraken-webui python manage.py createsuperuser
   ```

5. Open the public URL, or <http://localhost:8000> on the Docker host while there is no reverse proxy yet.

Reverse proxy: the container speaks plain HTTP on port 8000, so put a proxy with TLS in front of it and let it
redirect HTTP to HTTPS. With [Traefik](https://traefik.io/traefik), put the container into the network of Traefik,
remove `ports:` and add these labels to the service; `websecure` and `letsencrypt` are the names of the entry point
and the certificate resolver in the configuration of Traefik:

```yaml
labels:
  - traefik.enable=true
  - traefik.http.routers.kraken-webui.rule=Host(`kraken.example.com`)
  - traefik.http.routers.kraken-webui.entrypoints=websecure
  - traefik.http.routers.kraken-webui.tls.certresolver=letsencrypt
  - traefik.http.services.kraken-webui.loadbalancer.server.port=8000
```

and set in `.env`:

```dotenv
DJANGO_ALLOWED_HOSTS=kraken.example.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://kraken.example.com
# The address of Traefik, or the subnet of its Docker network
FORWARDED_ALLOW_IPS=172.18.0.0/16
```

During a flood of sign-in attempts, an answer can take 20 s, so the proxy must wait longer than that. Traefik has no
limit by default. If you set one in its static configuration (`traefik.yml`), use at least:

```yaml
serversTransport:
  forwardingTimeouts:
    responseHeaderTimeout: 30s
```

The cookies are only sent via HTTPS (`DJANGO_SECURE_COOKIES`, on by default). Any other proxy must pass WebSocket
connections to `/ws/` (nginx needs the `Upgrade` and `Connection` headers). To serve the web interface below a path,
e.g. `https://example.com/kraken/`, set `KRAKEN_URL_PREFIX=/kraken`; the proxy may forward the full path or strip the
prefix.

The container runs as the user `appuser` with the UID/GID `5556`: a bind mount for `/data` must be writable by it.

### Local

1. Prerequisite: read access to the private repository
   [Quantum-Electronic-Devices/Logos](https://github.com/Quantum-Electronic-Devices/Logos), either with a token in
   `GITHUB_TOKEN` or from the [GitHub CLI](https://cli.github.com/) (`gh auth login`). Alternatively, download
   [logo_small.svg](https://github.com/Quantum-Electronic-Devices/Logos/releases/latest/download/logo_small.svg) and
   [logo_small_dark.svg](https://github.com/Quantum-Electronic-Devices/Logos/releases/latest/download/logo_small_dark.svg).

2. Clone the repository.

3. Create a virtual environment and install the pinned dependencies, then the web interface itself, which gives it
   its version:

   ```bash
   python3 -m venv .venv
   . .venv/bin/activate
   python -m pip install --require-hashes -r requirements.txt
   python -m pip install --no-deps .
   ```

4. Download the QED logos into `static/`. The pages do not work without them:

   ```bash
   sync-git-assets
   ```

   Alternatively, put the two downloaded files into `static/`.

5. Create `.env` from [`.env.example`](.env.example) and set the key that signs the sessions:

   ```bash
   cp .env.example .env
   sed -i "s|^#DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(openssl rand -hex 32)|" .env
   ```

   The defaults expect MongoDB and the MQTT broker on `localhost`. Uncomment and change the other variables in `.env`
   as needed, see [Configuration](#configuration).

6. Collect the static files, create the user database and the first admin:

   ```bash
   python manage.py collectstatic --noinput
   python manage.py migrate
   python manage.py createsuperuser
   ```

7. Start the server and open <http://localhost:8000>:

   ```bash
   python manage.py serve
   ```

After an update (`git pull`), repeat the steps 3, 4 and 6 (without `createsuperuser`) and restart the server.

`serve` listens on `127.0.0.1` only. For other machines, put a reverse proxy with TLS in front of it as described
under [Docker](#docker), and set `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`.

## Configuration

The web interface is configured with environment variables. Locally, they can also be put in the file `.env` next to
`manage.py`; variables set in the environment win over the file. [`.env.example`](.env.example) lists all of them.

- The variables are read when the web interface starts: restart it after a change.
- An empty value counts as not set: the default is used.
- Booleans are `true`/`false`, `yes`/`no`, `on`/`off` or `1`/`0`.
- An invalid value stops the web interface at the start with a message that names the variable. That includes a
  `UVICORN_PORT` outside 1 to 65535.
- **Secrets as files**: every variable except those [read by uvicorn](#server) can be read from a file instead.
  Append `_FILE` to the name and give the path, e.g. `CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/db_password` (the
  Docker secrets convention). The file wins over the variable. In the container, it must be readable by the UID
  `5556`; a file that cannot be read is ignored with a warning.
- **Host names** of the PostgreSQL, MQTT and SMTP servers must not contain an underscore: it is not valid in a host
  name, although Docker uses it. Give a container called `mqtt_broker` a network alias, e.g. `mqtt-broker`.

### Web interface

| Variable                      | Default               | Description                                                                                          |
| ----------------------------- | --------------------- | ---------------------------------------------------------------------------------------------------- |
| `DJANGO_SECRET_KEY`           | random at each start  | Signs the sessions. Without a fixed key, every restart signs out all users. See `.env.example`.      |
| `DJANGO_SECRET_KEY_FALLBACKS` | (none)                | Comma-separated earlier keys: their sessions stay valid after a change of the key                    |
| `DJANGO_ALLOWED_HOSTS`        | `localhost,127.0.0.1` | Comma-separated host names the web interface is served under                                         |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | (empty)               | Comma-separated origins, e.g. `https://kraken.example.com`. Required behind a reverse proxy with TLS |
| `KRAKEN_URL_PREFIX`           | (none)                | The path the web interface is served below, e.g. `/kraken`                                           |
| `KRAKEN_BASE_URL`             | host of the request   | The address of the web interface for the links in emails, e.g. `https://kraken.example.com`          |
| `DJANGO_SECURE_COOKIES`       | `true` unless debug   | Send the cookies only via HTTPS. Set to `false` to use plain HTTP on another host than `localhost`   |
| `DJANGO_DATABASE_PATH`        | `data/webui.sqlite3`  | The SQLite database of the web interface. In the image: `/data/webui.sqlite3`                        |
| `KRAKEN_RESTORE_MAX_MB`       | `20`                  | The largest backup file in MB (1 to 1024) that the backup page restores                              |
| `DJANGO_SESSION_DAYS`         | `14`                  | Lifetime in days (1 to 365) of a login with "keep me signed in"                                      |
| `LOG_LEVEL`                   | `INFO`                | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`                                                    |
| `TZ`                          | `UTC`                 | Time zone used to display dates, e.g. `Europe/Berlin`                                                |
| `DJANGO_DEBUG`                | `false`               | Debug mode. Never enable it in production                                                            |

If `KRAKEN_BASE_URL` is unset and `DJANGO_ALLOWED_HOSTS` is `*` or allows every host below a domain (`.example.com`),
no emails are sent, as a forged host name could change their links.

### Server

Read by uvicorn. In the image, they must be set in the environment of the container.

| Variable              | Default     | Description                                                                                           |
| --------------------- | ----------- | ----------------------------------------------------------------------------------------------------- |
| `UVICORN_HOST`        | `127.0.0.1` | The address the server listens on. In the image: `0.0.0.0`                                            |
| `UVICORN_PORT`        | `8000`      | The port the server listens on (1 to 65535). With Docker, adjust the port mapping (`ports:`) to match |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Comma-separated addresses of the reverse proxies whose `X-Forwarded-*` headers are used               |

### Configuration database (MongoDB)

The same variables as the daemon.

| Variable                   | Default                     | Description                                                                               |
| -------------------------- | --------------------------- | ----------------------------------------------------------------------------------------- |
| `CONFIG_DATABASE_HOST`     | `mongodb://localhost:27017` | Connection string. May contain the credentials, which then replace the two settings below |
| `CONFIG_DATABASE_USER`     | (none)                      | User name                                                                                 |
| `CONFIG_DATABASE_PASSWORD` | (none)                      | Password                                                                                  |
| `CONFIG_DATABASE_NAME`     | `sensor_config`             | Name of the database                                                                      |
| `CONFIG_DATABASE_TIMEOUT`  | `2.0`                       | Server selection timeout in seconds (0.1 to 60)                                           |

The user needs the role `readWrite` on the configuration database. For example, in `mongosh` as an administrator:

```js
use admin
db.createUser({ user: "kraken-webui", pwd: passwordPrompt().replace(/\x1b?\[20[01]~/g, "").trim(), roles: [{ role: "readWrite", db: "sensor_config" }] })
```

A user created in `admin` signs in with `authSource=admin`, e.g.
`CONFIG_DATABASE_HOST=mongodb://database-server:27017/?replicaSet=rs0&authSource=admin`.

### Sensor data database (PostgreSQL)

Optional. Without a host, the data of sensors cannot be stored.

| Variable            | Default   | Description                                                                                   |
| ------------------- | --------- | --------------------------------------------------------------------------------------------- |
| `DATABASE_HOST`     | (none)    | `hostname[:port]` or a URL, e.g. `postgres://kraken:s%40cret@db:5433/sensors?sslmode=require` |
| `DATABASE_USER`     | (none)    | User name. Ignored if the URL contains one                                                    |
| `DATABASE_PASSWORD` | (none)    | Password. Ignored if the URL contains one                                                     |
| `DATABASE_NAME`     | `sensors` | Name of the database. Ignored if the URL contains one                                         |
| `DATABASE_TIMEOUT`  | `5.0`     | Timeout of the connection and of every statement in seconds (0.1 to 60)                       |

The URL is `postgres://[user[:password]@]host[:port][/dbname][?params]`. Several hosts are separated by commas, the
directory of a UNIX socket is percent-encoded (`postgres://%2Fvar%2Frun%2Fpostgresql/sensors`), and the parameters
are passed to libpq.

The web interface uses the tables `sensors` and `sensor_data`. For the user `kraken-webui`, set the following
privileges:

```sql
CREATE ROLE "kraken-webui" LOGIN PASSWORD 'secret';
GRANT SELECT, INSERT, UPDATE ON sensors TO "kraken-webui";
-- The name of the sequence: SELECT pg_get_serial_sequence('sensors', 'id');
GRANT USAGE ON SEQUENCE sensors_id_seq TO "kraken-webui";
GRANT SELECT ON sensor_data TO "kraken-webui";
-- Only to restore a backup that deletes rows, with their data:
GRANT DELETE ON sensors, sensor_data TO "kraken-webui";
```

`SELECT` on `sensor_data` is optional. Without it, the dialog that deletes a sensor always warns that its data stays
in the database, the connection test on the admin settings page shows a warning and the PostgreSQL dot of the header
is yellow ("connected (limited)"). The check looks up `sensor_data` by `sensor_id`, so the table needs an index that
starts with that column, e.g. `CREATE INDEX ON sensor_data (sensor_id, time DESC);`.

### MQTT broker

| Variable                | Default     | Description                                                                            |
| ----------------------- | ----------- | -------------------------------------------------------------------------------------- |
| `MQTT_HOST`             | `localhost` | The brokers the daemon publishes to: `host[:port]`, comma-separated. Default port 1883 |
| `MQTT_CLIENT_USER`      | (none)      | User name. It must be allowed to publish to `nodes/announce`                           |
| `MQTT_CLIENT_PASSWORD`  | (none)      | Password                                                                               |
| `MQTT_SUBSCRIBE_TOPICS` | `#`         | Comma-separated topic filters the live data subscribes to                              |
| `MQTT_TLS_INSECURE`     | `false`     | For testing only: `true` turns off the check of the certificate with `mqtts://`        |
| `REALTIME_HISTORY_SIZE` | `1000`      | Number of data points kept in memory per channel (1 to 100000)                         |

For an encrypted connection, use `mqtts://host[:port]` (default port 8883). The certificate of the broker is checked. If
your own certificate authority signed it, set `SSL_CERT_FILE` to a file with the trusted certificates.

With `MQTT_TLS_INSECURE=true`, any certificate is accepted: anyone on the network can pose as the broker and read the
password. Use it for testing only. It cannot be set on the admin settings page.

### Email (SMTP)

Without a server and a sender, no emails are sent and "Forgot your password?" is not offered.

| Variable             | Default | Description                                                            |
| -------------------- | ------- | ---------------------------------------------------------------------- |
| `SMTP_HOST`          | (none)  | URL of the SMTP server, e.g. `smtp+ssl://mail.example.com`             |
| `SMTP_HOST_USER`     | (none)  | User name. Ignored if the URL contains one. Without a user, no sign-in |
| `SMTP_HOST_PASSWORD` | (none)  | Password. Ignored if the URL contains one                              |
| `SMTP_FROM`          | (none)  | Sender of the emails, e.g. `Kraken <kraken@example.com>`               |
| `SMTP_TIMEOUT`       | `10.0`  | Timeout of the connection in seconds (0.1 to 60)                       |

The scheme of the URL selects the encryption: `smtp+ssl://` (TLS from the start, port 465), `smtp+tls://` (STARTTLS,
port 587) or `smtp://` (none, port 25). Add `:port` for another port.

### Admin settings page

Admins can change the connection settings (`CONFIG_DATABASE_*`, `DATABASE_*`, `MQTT_*` except `MQTT_TLS_INSECURE`,
`REALTIME_HISTORY_SIZE`, `SMTP_*`), `DJANGO_SESSION_DAYS` and `LOG_LEVEL` on the admin settings page. Changes take
effect without a restart.

For each of these settings, the environment variable (or its `_FILE`) wins and locks the setting on the page. Without
it, the value stored on the page is used, else the default. The stored values, including the passwords, are kept in
the SQLite database: protect it like the `.env` file.

## Development

See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for the development stack, the tests and linters, the Docker image and
the dependency updates.

The simulation of attacks on the sign-in is an optional test, which a normal test run skips. Run it after a change to the
queue of the sign-in or its settings:

```bash
LOGIN_SIMULATION=true python manage.py test core.tests.test_login_simulation
```

## License

This project is licensed under the GPL v3 license - see the [LICENSE](LICENSE) file for details.

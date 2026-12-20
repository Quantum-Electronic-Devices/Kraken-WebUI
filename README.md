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
- [Project Structure](#project-structure)
- [Deployment](#deployment)
- [Local Development](#local-development)
- [Sync GitHub Assets](#sync-github-assets)
- [Docker Image](#docker-image)
- [Dependencies](#dependencies)
- [License](#license)

<!-- END doctoc -->

## Features

- **Configuration editor**: edit the sensor hosts and sensors (generic SCPI/GPIB devices, Tinkerforge bricks and
  bricklets, LabNodes) stored in the MongoDB configuration database of the daemon. The forms are generated from the
  database models of the daemon (the package `kraken-config-models`, see [Dependencies](#dependencies)), so the
  editor validates the same fields the daemon does. The daemon watches the
  database (change streams) and applies changes immediately. The web interface watches it too: changes made by other
  users, the daemon or mongosh show up live in every open window (pushed over the WebSocket of the page).
  Every document carries a revision (`_revision`, also sent as `ETag`); changes must send it in the `If-Match` header
  and are refused with `412` if the document was changed in the meantime, so nobody overwrites a newer version.
- **Topology graph**: an overview of which daemon node serves which hosts and which sensors are attached to them.
- **Live data**: the web interface subscribes to the MQTT broker the daemon publishes to and streams the
  measurements to the browser (over the WebSocket of the page) for live plots. A short history per channel is kept in memory, so
  a freshly opened plot is not empty. The state of the MQTT connection, the latest value of every channel, the
  Kraken nodes, their hosts and the devices the hosts see, and the logs of the nodes are pushed to the pages over a
  WebSocket (`/ws/live/`) whenever they change, so the pages do not poll the JSON API.
- User accounts with three roles: _viewer_ (any active user, read-only), _editor_ (staff, may change the sensor
  configuration) and _admin_ (superuser, may additionally use the admin settings: connection settings and user
  accounts). Users sign in with their username or their email address. Passwords are stored as Argon2 hashes.

The web interface is a Django application served via ASGI by [uvicorn](https://www.uvicorn.org/). It runs as a single
process, because the live data hub (MQTT subscription and history buffer) lives in the process. Its own SQLite
database only holds the user accounts and sessions.

## Project Structure

- `config/`: Django settings, URL routing and the ASGI entry point
- `core/`: shared views (health check) and API helpers
- `configdb/`: the configuration editor (MongoDB of the daemon)
- `topology/`: the topology graph
- `realtime/`: the MQTT subscriber, the live data stream and the WebSocket endpoint (Django Channels)
- `service/`: the admin settings (connection settings that override the defaults, user management) and the
  effective settings used by `configdb` and `realtime`
- `web/`: the page shells (login, topology, live data, configuration); the pages are filled by the JavaScript
  modules in `static/js/pages/` from the JSON API
- `templates/`, `static/`: HTML templates and static assets
- `docker/`: support files of the image (entrypoint, health check) and of the development stack (Mosquitto
  configuration, example data, fake data publisher)

## Deployment

The image is published to the GitHub container registry. It expects an existing MongoDB (a replica set, as required
by the daemon) and an MQTT broker, usually the ones used by the daemon. With a standalone MongoDB (no change streams)
the configuration editor still works, but only the changes made through the web interface are shown live.

Basic example `docker-compose.yml`:

```yaml
services:
  kraken-webui:
    image: ghcr.io/quantum-electronic-devices/kraken-webui:latest
    container_name: kraken-webui
    restart: always
    ports:
      - "127.0.0.1:8000:8000" # Put a reverse proxy with TLS in front of it
    volumes:
      - kraken-webui-data:/data # The user database
    environment:
      - DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key
      - DJANGO_ALLOWED_HOSTS=kraken.example.com
      - DJANGO_CSRF_TRUSTED_ORIGINS=https://kraken.example.com
      - CONFIG_DATABASE_HOST=mongodb://database-server:27017/?replicaSet=rs0
      - CONFIG_DATABASE_USER=kraken
      - CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/sensors_database_password
      - MQTT_HOST=mqtt-broker
      - MQTT_SUBSCRIBE_TOPICS=sensors/#
      - TZ=Europe/Berlin
    secrets:
      - django_secret_key
      - sensors_database_password

secrets:
  django_secret_key:
    file: ./secrets/django_secret_key
  sensors_database_password:
    file: ./secrets/sensors_database_password

volumes:
  kraken-webui-data:
```

Notes:

- The container applies the database migrations at every start, then starts uvicorn on port 8000. Set
  `UVICORN_PORT` to use another port, and adjust the port mapping (`ports:`) to match.
- The user database is stored on the volume at `/data` (`DJANGO_DATABASE_PATH`). The container runs as the
  unprivileged user `appuser` with the fixed UID/GID `5556`; a bind-mounted directory or a secret file must be
  readable (and `/data` writable) by this user.
- Request bodies larger than 2.5 MiB (Django's `DATA_UPLOAD_MAX_MEMORY_SIZE`) are refused with 413. Set a body
  limit at the reverse proxy as well, e.g. the `buffering` middleware of Traefik with `maxRequestBodyBytes=3000000`.
- TLS is expected to be handled by a reverse proxy in front of the container (e.g. Traefik). Set
  `DJANGO_CSRF_TRUSTED_ORIGINS` to the public URL, and `FORWARDED_ALLOW_IPS` to the address of the proxy, so uvicorn
  trusts its `X-Forwarded-*` headers. The proxy must pass WebSocket connections to `/ws/` (Traefik does by default,
  nginx needs the `Upgrade` and `Connection` headers), and the public host name must be in `DJANGO_ALLOWED_HOSTS`:
  WebSocket connections from other origins are refused. Without the WebSocket, the pages show "Connection to the
  server lost".
- Let the proxy redirect HTTP to HTTPS and send the `Strict-Transport-Security` header (HSTS); the application sets
  neither, so `manage.py check --deploy` warns about both (`security.W004`, `security.W008`). With Traefik labels:

  ```yaml
  labels:
    - traefik.http.routers.kraken-webui.rule=Host(`kraken.example.com`)
    - traefik.http.routers.kraken-webui.entrypoints=websecure
    - traefik.http.routers.kraken-webui.tls=true
    - traefik.http.routers.kraken-webui.middlewares=kraken-webui-hsts
    - traefik.http.middlewares.kraken-webui-hsts.headers.stsSeconds=31536000
  ```

  and redirect the `web` entry point to `websecure` in the static configuration of Traefik
  (`--entrypoints.web.http.redirections.entrypoint.to=websecure`). Start with a short `stsSeconds` if other services
  on the same domain may still need plain HTTP.

- The Docker health check requests `/health/` with the first host name of `DJANGO_ALLOWED_HOSTS`.

### Serving from a sub-path

To serve the web interface below a path, e.g. `https://example.com/kraken/`, set `KRAKEN_URL_PREFIX` to that path.
All links, redirects, static files, the API and the WebSocket then start with it. The proxy may forward the full path
(`/kraken/static/...`) or strip the prefix first (e.g. Traefik's `StripPrefix` middleware): both work, so no
`StripPrefix` is needed. Do not set uvicorn's `UVICORN_ROOT_PATH` as well; it is not needed.

Example with Traefik, which forwards the full path:

```yaml
services:
  kraken-webui:
    image: ghcr.io/quantum-electronic-devices/kraken-webui:latest
    environment:
      - KRAKEN_URL_PREFIX=/kraken
      - DJANGO_ALLOWED_HOSTS=example.com
      # The origin only, without the path
      - DJANGO_CSRF_TRUSTED_ORIGINS=https://example.com
      # For the links in emails; with or without the prefix
      - KRAKEN_BASE_URL=https://example.com/kraken
      # ... the other settings, see above
    labels:
      traefik.enable: "true"
      traefik.http.routers.kraken.rule: Host(`example.com`) && PathPrefix(`/kraken`)
      traefik.http.routers.kraken.entrypoints: websecure
      traefik.http.routers.kraken.tls: "true"
      traefik.http.services.kraken.loadbalancer.server.port: 8000
```

The session and CSRF cookies keep the path `/`. They have names of their own (`kraken_sessionid`, `kraken_csrftoken`),
so they do not clash with other applications on the same host. The Docker health check needs no change: requests
without the prefix, such as `/health/` from inside the container, are served as well.

### Permissions of secret files

A secret passed as a file (`..._FILE`) is read by the user of the container, `appuser` with the UID/GID `5556`, not
by root. Docker Compose mounts a file-based secret (`secrets: file:`) as it is: the owner and the mode of the file on
the host apply inside the container. A file the container cannot read is ignored with a warning,
`Ignoring NAME_FILE: cannot read <path> (Permission denied). Using NAME instead, if set.`

Give the files to the UID `5556` with the group `root`, and keep them away from everyone else:

```bash
sudo chown 5556:root secrets/*
sudo chmod 400 secrets/*
```

The UID does not need to exist on the host. A file created with `openssl` or `echo` is readable by everyone by default
(mode `644`), which works, but exposes the secret to every user of the host.

In Docker Swarm, the secret can be given to the user of the container in the stack file instead, independent of the
file on the host:

```yaml
services:
  kraken-webui:
    secrets:
      - source: django_secret_key
        uid: "5556"
        gid: "0"
        mode: 0400
```

### Creating the first admin user

There is no user after the first start. Create a superuser (a staff account that can change the configuration):

```bash
docker compose exec kraken-webui python manage.py createsuperuser
```

Further users can be created by an admin on the users page of the admin settings, the same way or with
`python manage.py shell`.

**An existing database must be recreated.** The user accounts are keyed by UUIDs (see
[User accounts](#user-accounts)). This changed the schema of the SQLite database, and the migrations were replaced by a
single initial migration per app. As this is still a test setup, there is no migration from a database created before:
delete it (the file `DJANGO_DATABASE_PATH`, e.g. the `kraken-webui-data` volume of the Docker image) and start again.
The container creates the new database at its next start; then create the admin again with `createsuperuser`. The
database also holds the sessions and the settings saved on the admin settings page, so everybody signs in again and
these settings must be entered again.

### Signing in

Users sign in with their username or their email address in the same field. The input is looked up as a username
first (case-sensitive); only if no user has this username is it looked up as an email address, ignoring the case.
Inactive users cannot sign in. The web interface keeps email addresses unique (see [User accounts](#user-accounts)),
but `createsuperuser` and `manage.py shell` do not check this: an email address shared by several active users cannot
be used to sign in, those users sign in with their username.

Each client address and each account may try to sign in once per second: a faster attempt is not refused but waits
until the second is over, and of several quick attempts only the latest is checked (the others get an empty status
429, which the browser has already given up). The username and the email address of an account, and other spellings
of them (e.g. full-width letters, or another case of the email address), count as the same account. A name that
belongs to no account is limited the same way, per name ignoring the case, so that the limit does not tell which
accounts exist. Delayed and dropped attempts are logged as warnings.

The limit slows down guessing passwords, but it cannot tell the attempts of the owner from those of somebody else:
whoever sends attempts for an account faster than once per second from anywhere keeps the attempts of its owner
waiting or dropped, so that the owner cannot sign in while it goes on. The warnings in the log show such attempts.
Behind a reverse proxy, the client address is the one in its `X-Forwarded-For` header if `FORWARDED_ALLOW_IPS` names
the proxy, otherwise all clients share the address of the proxy, and so a single limit of one attempt per second for
everybody.

### User accounts

Each user is identified by a random UUID that never changes, not by the username: the JSON API
(`/api/service/users/<uuid>/`), the live updates, the sessions and the links that are mailed use the UUID. The username
is only the name to sign in with and the label that is shown. The "changed by" of the configuration names the user by
the current username when it is shown, and a user deleted since as "a deleted user".

Every user has a profile page at `/accounts/profile/` (the username in the site header links to it) to change their
first and last name, their email address and their password. A new password needs the current one and must pass the
password validators; changing it keeps the user signed in. A new email address needs the current password too, so that
someone at an unattended session cannot set their own address and take the account over with "Forgot your password?".
The current password, of a new email address or a new password, is checked at most five times per user in 15
minutes, also when it is correct, so that the profile cannot be used to guess it; for a new email address only for a
save that would otherwise succeed (a malformed address, another invalid field or a failed password change costs no
check), for a new password only once the new password itself and the other fields are valid, so that a typo costs no
check. Only an admin can change the username
and the role, on the users page of the admin settings, where admins also change the name and the email address of any
user. A new username is checked like the username of a new user: it must not belong to another user (the case counts,
as when signing in, but other spellings such as full-width letters count as the same name), and the renamed user stays
signed in.
An admin can demote their own account there while another active admin is left, after entering their password
(counted against the same five checks), but never deactivate or delete it.

The users page shows the changes of other admins at once. A role another admin changed meanwhile is taken with the tag
"updated by" and the name of that admin, unless the admin on the page picked another role for that user: then both
roles are shown below the row, with "Keep mine" and "Use theirs", and "Save changes" waits until one is chosen. A role
changed at the same moment, or while the page was not connected, is refused by the server when saving and shown the
same way. The server keeps who last changed the role of each user and when, so that the page names the right admin
even if several changes arrive together.

A password an admin sets for another user, when creating the user or with "Reset password", must be changed by the
user after signing in, as the admin knows it. Until then the user only gets the profile page: the other pages lead
there, the API answers `403` and the WebSocket only sends the profile. The new password must differ
from the old one. A new password set with "Forgot your password?" counts as well. The users page marks the users who
must still change their password. An admin who changes their own password there need not change it again.

Email addresses are optional, but no two users may have the same one, ignoring the case: the users page and the profile
page refuse an address that belongs to another user. On the profile page, this is only checked after the current
password, so a user may enter their password and only then learn that the address is taken. This is deliberate: someone
at an unattended session must not find out which addresses have an account. Addresses that several active users already
share (e.g. created with `createsuperuser`) are reported by the system check `service.W001`, which runs with
`manage.py migrate` (at every start of the Docker image) and `manage.py check --database default`.

An address a user enters on the profile page is not confirmed until the user opens the link mailed to it and presses
"Confirm" (only opening the link confirms nothing, as mail scanners open links, too). The link is valid for one day; the
profile page can send it again, at most three emails per hour and address and five per hour and user. A user may try at
most 3 new addresses per hour, so that the profile cannot be used to test which addresses have an account. Changing only
the case of the own address is a new address: it needs the password and must be confirmed again, as the part before the
`@` is case-sensitive (RFC 5321) and may reach another mailbox. Addresses set by an admin, and those stored before the web interface could
send emails, count as confirmed. The users page marks the addresses that are not confirmed yet.

While the web interface can send emails (see [Email](#email)), the login page offers "Forgot your password?": a link
mailed to the address sets a new password and signs out the other sessions. It is valid for 30 minutes and only once.
It is only sent to an active user whose address is confirmed and belongs to no other user; the page answers the same
way for any address, so it does not tell which addresses have an account. A client may ask for 3 links per hour, and
an address gets at most 3 emails per hour. Admins may reset their own password this way, too.

### Email

The web interface sends emails, e.g. the links that confirm an email address, through an SMTP server (`SMTP_*`
below, or the "Email" section of the admin settings). Without a server and a sender it sends none.

The server is a URL whose scheme selects the encryption, like the email URLs of django-environ:

| Scheme        | Encryption                               | Default port |
| ------------- | ---------------------------------------- | ------------ |
| `smtp+ssl://` | SSL (TLS from the start)                 | 465          |
| `smtp+tls://` | STARTTLS (upgrades the plain connection) | 587          |
| `smtp://`     | none                                     | 25           |

Add `:port` for another port, e.g. `smtp+tls://mail.example.com:2525`; an IPv6 address goes in brackets
(`smtp+ssl://[2001:db8::25]`). The URL may contain the credentials, `smtp+ssl://user:password@mail.example.com`,
percent-encoded like the database hosts: a user name with an `@`, like `mail@example.com`, is written
`smtp+ssl://mail%40example.com:password@mail.example.com`. Written as is it works too, as the user information ends at
the last `@` and is encoded automatically; a `:` in the user name must be `%3A`. Each of them replaces its separate
setting (`SMTP_HOST_USER`, `SMTP_HOST_PASSWORD`), and the password is masked on the settings page. A path or a query is
refused, and so is `smtps://`, because it means STARTTLS to django-environ but SSL elsewhere.

The emails are sent in the background, so a page never waits for the server; failures are logged. "Test connection"
signs in to the server, "Send test email" sends an email to the admin's own address, both with the values entered on
the page before they are saved.

The links in the emails start with `KRAKEN_BASE_URL`, e.g. `https://kraken.example.com`. Without it, they use the host
of the request, which must be one of `DJANGO_ALLOWED_HOSTS`. Set it behind a reverse proxy that changes the host or
the scheme.
If `KRAKEN_BASE_URL` is unset and `DJANGO_ALLOWED_HOSTS` is `*` or allows every host below a domain (`.example.com`),
a forged host could make the links point to another server, so the web interface sends no emails at all (and does not
offer "Forgot your password?"); it logs an error when it starts.

### Environment Variables

All secrets (marked with \*) can also be passed as a file, following the Docker secrets convention: append `_FILE` to
the name and pass the path of the file, e.g. `CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/db_password`. The names
of the daemon settings are the same as for the daemon, so both can share an environment file.

The variables are read with [pydantic-settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)
(`config/settings_sources.py`). Values are taken as they are: a `$` has no special meaning (it may still have one to the
shell or to Docker Compose). A line break at the end of a value or of a secret file is ignored, and an empty value, or
an empty secret file, counts as not set: the default is used. A secret file is read again whenever the setting is read,
so a changed file takes effect without a restart where the setting can also be changed on the admin settings page. A
secret file that cannot be read is ignored with a warning in the log, and the variable without `_FILE`, or the default,
is used instead. An invalid value, e.g. `DJANGO_DEBUG=maybe` or a log level that does not exist, stops the web interface
at the start with a message naming the variable (never its value). That includes a `UVICORN_PORT` outside 1 to 65535:

```text
ERROR:    Invalid settings:
  DJANGO_DEBUG: Input should be a valid boolean, unable to interpret input
```

Booleans are `true`/`false`, `yes`/`no`, `on`/`off` or `1`/`0` (any case).

Outside of Docker, e.g. for development, the variables can also be put in a `.env` file next to `manage.py`
(`NAME=value`, one per line, `#` for comments). `.env.example` lists all of them with their defaults; copy it with
`cp .env.example .env` and uncomment what you need. Variables already set in the environment take precedence over the
file, and settings from the file are locked on the admin settings page like any other environment variable. The file
is ignored by git and not copied into the Docker image; with Docker Compose use `env_file: .env` instead.

| Variable                      | Default                     | Description                                                                                                                                   |
| ----------------------------- | --------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `DJANGO_SECRET_KEY`\*         | random key at each start    | Signs the sessions. Without a fixed key every restart logs out all users. See [Generating `DJANGO_SECRET_KEY`](#generating-django_secret_key) |
| `DJANGO_ALLOWED_HOSTS`        | `localhost,127.0.0.1`       | Comma-separated host names the web interface is served under                                                                                  |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | (empty)                     | Comma-separated origins, e.g. `https://kraken.example.com`. Required behind a TLS-terminating reverse proxy                                   |
| `DJANGO_DEBUG`                | `false`                     | Debug mode. Never enable it in production                                                                                                     |
| `DJANGO_SECURE_COOKIES`       | `true` (unless debug)       | Send the session and CSRF cookies only via HTTPS. Set to `false` when testing the image without TLS on another host than localhost            |
| `DJANGO_DATABASE_PATH`\*      | `/data/webui.sqlite3`       | The SQLite database with the user accounts and sessions                                                                                       |
| `CONFIG_DATABASE_HOST`\*      | `mongodb://localhost:27017` | MongoDB connection string of the daemon configuration database. May contain the credentials, see [below](#credentials-in-the-database-host)   |
| `CONFIG_DATABASE_USER`\*      | (none)                      | MongoDB user name. Ignored if the host contains credentials                                                                                   |
| `CONFIG_DATABASE_PASSWORD`\*  | (none)                      | MongoDB password. Ignored if the host contains credentials                                                                                    |
| `CONFIG_DATABASE_NAME`\*      | `sensor_config`             | Name of the configuration database. The daemon uses `sensor_config`                                                                           |
| `CONFIG_DATABASE_TIMEOUT`\*   | `2.0`                       | Server selection timeout of the configuration database in seconds (0.1 to 60)                                                                 |
| `DATABASE_HOST`\*             | (none)                      | PostgreSQL sensor data database: `hostname[:port]` or a URL, see [below](#the-sensor-data-database). Required to store the data of sensors    |
| `DATABASE_USER`\*             | (none)                      | PostgreSQL user name. Ignored if the URL in `DATABASE_HOST` contains a user                                                                   |
| `DATABASE_PASSWORD`\*         | (none)                      | PostgreSQL password. Ignored if the URL in `DATABASE_HOST` contains a password                                                                |
| `DATABASE_NAME`\*             | `sensors`                   | Name of the sensor data database. Ignored if the URL in `DATABASE_HOST` contains a database name                                              |
| `DATABASE_TIMEOUT`\*          | `5.0`                       | Timeout of the connection and of every statement on the sensor data database in seconds (0.1 to 60)                                           |
| `MQTT_HOST`\*                 | `localhost`                 | The MQTT broker(s) the daemon publishes to, `host[:port]`, comma-separated                                                                    |
| `MQTT_CLIENT_USER`\*          | (none)                      | MQTT user name. It must be allowed to publish to `nodes/announce`, which asks the Kraken nodes to publish their status again                  |
| `MQTT_CLIENT_PASSWORD`\*      | (none)                      | MQTT password                                                                                                                                 |
| `MQTT_SUBSCRIBE_TOPICS`       | `#`                         | Comma-separated topics (wildcards allowed) the live data view subscribes to                                                                   |
| `REALTIME_HISTORY_SIZE`\*     | `1000`                      | Number of data points kept in memory per channel (1 to 100000)                                                                                |
| `LOG_LEVEL`\*                 | `INFO`                      | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`)                                                                                   |
| `DJANGO_SESSION_DAYS`\*       | `14`                        | Lifetime in days (1 to 365) of a login with "keep me signed in". Without it, the session ends when the browser is closed                      |
| `SMTP_HOST`\*                 | (none)                      | URL of the SMTP server that sends the emails, e.g. `smtp+ssl://example.com`, see [Email](#email). Without it, no emails are sent              |
| `SMTP_HOST_USER`\*            | (none)                      | User name on the SMTP server. Ignored if the URL in `SMTP_HOST` contains a user. Without it, Kraken does not sign in                          |
| `SMTP_HOST_PASSWORD`\*        | (none)                      | Password on the SMTP server. Ignored if the URL in `SMTP_HOST` contains a password                                                            |
| `SMTP_FROM`\*                 | (none)                      | Sender of the emails, e.g. `Kraken <kraken@example.com>`. Without it, no emails are sent (warned at startup)                                  |
| `SMTP_TIMEOUT`\*              | `10.0`                      | Timeout of the connection to the SMTP server in seconds (0.1 to 60)                                                                           |
| `KRAKEN_BASE_URL`             | (none)                      | The address of the web interface for the links in emails, e.g. `https://kraken.example.com`. Default: the host of the request                 |
| `KRAKEN_URL_PREFIX`           | (none)                      | The path the web interface is served below, e.g. `/kraken`, see [Serving from a sub-path](#serving-from-a-sub-path)                           |
| `TZ`\*                        | `UTC`                       | Time zone used to display dates                                                                                                               |
| `FORWARDED_ALLOW_IPS`         | `127.0.0.1`                 | Read by uvicorn: comma-separated addresses of reverse proxies whose `X-Forwarded-*` headers are trusted                                       |
| `UVICORN_PORT`                | `8000`                      | Read by uvicorn: the port the web interface listens on inside the container (1 to 65535). The health check follows it                         |
| `UVICORN_HOST`                | `0.0.0.0`                   | Read by uvicorn: the address the web interface listens on inside the container                                                                |

#### Credentials in the database host

Instead of `CONFIG_DATABASE_USER` and `CONFIG_DATABASE_PASSWORD`, the credentials can be part of the connection
string, e.g. `CONFIG_DATABASE_HOST=mongodb://kraken:s%40cret@database-server:27017/?authSource=admin` (or
`mongodb+srv://...`). Special characters in the user name and password (`@ : / ? # [ ] + %` and spaces) are
percent-encoded automatically, in the environment variable and on the settings page, e.g.
`mongodb://kraken:p@ss/word@db` is used as `mongodb://kraken:p%40ss%2Fword@db`. The user information ends at the last
`@` before the `?` of the options, and the first `:` separates the user name from the password, so a user name must
not contain a `:` (encode it as `%3A`). A `%` followed by two hex digits is taken as already encoded: write a literal
`%41` in a password as `%2541`.

If the host contains user information (`user@` or `user:password@`), the client takes the credentials from the URI
only: the username and password settings, from the environment or the admin settings page, are ignored, and a warning
naming them (without the password) is logged at startup. The admin settings page never shows the password of the
host: it is replaced by `********` there, in connection test results and in error messages. The username and password
fields are locked ("Taken from the host URL") as long as the host contains credentials.

#### The sensor config database

The web interface keeps the hosts and sensors in the configuration database in MongoDB (`CONFIG_DATABASE_NAME`,
default `sensor_config`), which it shares with the sensor daemon.

##### Privileges of the database user

The web interface reads, creates, changes and deletes the documents of the hosts and sensors, and follows the changes
made by others (the "Live" line). The user therefore needs:

| Privilege                            | On                         | Used for                                  |
| ------------------------------------ | -------------------------- | ----------------------------------------- |
| `find`, `insert`, `update`, `remove` | the configuration database | read, create, change and delete documents |
| `changeStream`                       | the configuration database | follow the changes of others              |

The built-in role `readWrite` on the configuration database covers them. For example, with the user `kraken-webui`,
created in the `admin` database with `mongosh` as an administrator:

```js
use admin
db.createUser({ user: "kraken-webui", pwd: passwordPrompt().replace(/\x1b?\[20[01]~/g, "").trim(), roles: [{ role: "readWrite", db: "sensor_config" }] })
```

`passwordPrompt()` asks for the password instead of leaving it in the shell history. A user created in `admin` signs
in with `authSource=admin`:

```shell
CONFIG_DATABASE_HOST=mongodb://database-server:27017/?authSource=admin
CONFIG_DATABASE_USER=kraken-webui
CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/mongodb_password
```

The connection test on the admin settings page reports a user that may not change the database. Two things must be
set up on the MongoDB server itself:

- **Authentication:** without `security.authorization: enabled`, MongoDB lets every client do everything and the user
  above is not checked, see [Enable access control](https://www.mongodb.com/docs/manual/tutorial/enable-authentication/).
- **A replica set:** the web interface follows the changes of the configuration with a change stream, which MongoDB
  only offers on a replica set. A single server can be a replica set of one member, see
  [Convert a standalone to a replica set](https://www.mongodb.com/docs/manual/tutorial/convert-standalone-to-replica-set/).
  Without it, the web interface still works, but the changes of others only show after a reload and the "Live" line
  says "Live updates unavailable".

#### The sensor data database

`DATABASE_HOST` takes one of these forms:

| Form                                    | Example                                                                                                                            |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `hostname` or `hostname:port`           | `timescaledb`, `192.0.2.1:5433` (default port 5432)                                                                                |
| URL                                     | `postgres://kraken:s%40cret@db:5433/sensors?sslmode=require`                                                                       |
| URL with the directory of a UNIX socket | `postgres:////var/run/postgresql/sensors`, `postgres://kraken@//var/run/postgresql/sensors`                                        |
| the same, percent-encoded               | `postgres://%2Fvar%2Frun%2Fpostgresql:5433/sensors`                                                                                |
| URL without a host (default of libpq)   | `postgres:///sensors`                                                                                                              |
| URL with several hosts                  | `postgres://kraken@db1:5433,db2,[::1]/sensors?target_session_attrs=read-write`, `postgres://%2Fvar%2Frun%2Fpostgresql,db2/sensors` |

The URL is read like the database URLs of django-environ: `scheme://[user[:password]@]host[:port][/dbname][?params]`
with the scheme
`postgres`, `postgresql`, `psql`, `pgsql` or `postgis`, every part optional. With a socket, the last path segment is
the database name. (The `postgres://path/dbname` of the django-environ documentation means such an absolute path, i.e.
four slashes; `postgres://path/dbname` itself connects to the host `path`.)

Several hosts are separated by commas, as libpq takes them: each is a hostname, a bracketed IPv6 address or a
percent-encoded socket directory, with its own optional port (default 5432). libpq tries them in order;
`target_session_attrs` (e.g. `read-write`) and `load_balance_hosts` choose among them. `hostname[:port]` without a
scheme is always a single host.

The user, password, port and database name of the URL replace `DATABASE_USER`, `DATABASE_PASSWORD`, the default port
and `DATABASE_NAME` (also the values stored on the admin settings page, where these fields are then locked); a
warning naming the ignored settings is logged at startup. The parts left out are taken from these settings, e.g.
`postgres://kraken@db/sensors` with the password in `DATABASE_PASSWORD_FILE`. The credentials are percent-encoded
automatically and masked like those of [the configuration database host](#credentials-in-the-database-host).

The query parameters are passed to libpq, e.g. `sslmode`, `sslrootcert`, `target_session_attrs`,
`load_balance_hosts` or `options`.
Rejected are the parts of the URL itself (`host`, `port`, `dbname`, `user`, `password`), `sslpassword`,
`connect_timeout` (set `DATABASE_TIMEOUT` instead) and the Django settings that django-environ reads from a database
URL, such as `conn_max_age`.

##### Privileges of the database user

The web interface uses the table `sensors`: every channel of a sensor has a row, which holds whether its data is
stored and its label. The configuration editor reads and writes these rows; saving a sensor adds the missing rows,
disabled, and disables the rows of removed channels and deleted sensors. Rows are never deleted. Of the data in
`sensor_data` it only asks whether a sensor has any, before the sensor is deleted. The user therefore needs:

| Privilege                    | On                                      | Used for                                |
| ---------------------------- | --------------------------------------- | --------------------------------------- |
| `SELECT`, `INSERT`, `UPDATE` | the table `sensors`                     | find, create, relabel and disable rows  |
| `USAGE`                      | the sequence of the column `sensors.id` | the id of a new row                     |
| `SELECT`                     | the table `sensor_data`                 | whether a sensor to delete has any data |

`SELECT` on `sensor_data` is optional: without it, the dialog that deletes a sensor always warns that its data stays
in the database, whether the sensor has data or not. The check looks up `sensor_data` by `sensor_id`, so the table
needs an index that starts with that column, e.g. `CREATE INDEX ON sensor_data (sensor_id, time DESC);`.

For example, with the user `kraken-webui` (`DATABASE_USER=kraken-webui`). The
name must be quoted in SQL because of the hyphen:

```sql
CREATE ROLE "kraken-webui" LOGIN PASSWORD 'secret';
GRANT SELECT, INSERT, UPDATE ON sensors TO "kraken-webui";
-- The name of the sequence: SELECT pg_get_serial_sequence('sensors', 'id');
GRANT USAGE ON SEQUENCE sensors_id_seq TO "kraken-webui";
GRANT SELECT ON sensor_data TO "kraken-webui";
```

Run it in the sensor data database. The user also needs `CONNECT` on the database and `USAGE` on the schema of
`sensors`, which PostgreSQL grants to everyone for the schema `public` by default. The connection test on the admin
settings page reports missing privileges. A missing `SELECT` on `sensor_data` does not fail it, but is shown as a
warning, and the PostgreSQL dot of the header is yellow ("connected (limited)"; the tooltip tells admins why).

### Admin Settings

Admins can override the connection settings of the configuration database (`CONFIG_DATABASE_*`), of the sensor data
database (`DATABASE_*`), of the MQTT broker (`MQTT_*`, `REALTIME_HISTORY_SIZE`) and of the SMTP server (`SMTP_*`), the
session length (`DJANGO_SESSION_DAYS`) and the log level (`LOG_LEVEL`) in the web interface (JSON API under `/api/service/`). For
every setting, an environment variable set to a non-empty value (or its `_FILE` secret) wins and locks the setting in
the web interface; otherwise the value stored in the web interface is used, otherwise the default above. The stored
values, including the passwords, are kept in the SQLite database, so protect it like the environment file.

A host with credentials stored on the settings page is shown as `mongodb://user:********@host...`. Saving it with the
eight stars unchanged keeps the stored password, but only if nothing else in the URI changed. If the user, a host, a
port, the database or an option is changed, the stars are rejected and the password has to be entered again, so that
the stored password is never sent to another server. Any other password replaces the stored one. A password that really is `********` must be percent-encoded
(`%2A%2A%2A%2A%2A%2A%2A%2A`).

The same holds for the separate passwords: if the host of a database, the MQTT brokers, or the SMTP server or port
change, "Save changes", "Test connection" and "Send test email" first ask for the password of that server in a dialog
(one after another if several servers change). The password entered is compared with the stored one, or with the one
set in the environment, and never stored: the current password is kept and used for the new server. A new password
typed into the password field is stored instead and needs no dialog. After ten attempts per password within 15
minutes, further ones are refused, so that the password cannot be guessed.

Changes take effect without a restart: the MongoDB client is reconnected on the next request, the history size of the
live data is changed in place, the MQTT listener is restarted with the new settings and a new log level is set on the
loggers right away (a stored log level is also applied when the server starts). A new session length applies to
future logins with "keep me signed in"; existing sessions keep their expiry. This relies on the single uvicorn
process: the change is applied in the process that handles the request.

### Generating `DJANGO_SECRET_KEY`

Any long random string works. Generate one with Python's standard library:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

The result only contains letters, digits, `-` and `_`, so it needs no quoting in shell commands, `.env` files or
Compose files.

OpenSSL works as well:

```bash
openssl rand -base64 48
```

Use `48`, not a larger number: OpenSSL wraps base64 output after 64 characters, and 48 random bytes are exactly one
line. The result can also contain `+` and `/`, which are unproblematic in the formats above.

Django's own generator (`get_random_secret_key()`) is equally secure, but its keys can contain `$` and `#`, which
those formats interpret.

To create the secret file used by the Compose example above:

```bash
mkdir -p secrets && openssl rand -base64 48 > secrets/django_secret_key
```

The trailing newline is removed when the file is read.

Generate a separate key for each deployment and keep it out of the repository and the image (e.g. in the untracked
`secrets/` folder). Changing the key logs out all users.

## Local Development

### With Docker Compose

`docker-compose.yml` starts a complete development stack:

- `kraken-webui`: the web interface (`dev` image target) at <http://localhost:8000>. The source tree is mounted into the
  container and uvicorn reloads on changes. Debug mode is enabled and the cookies work without TLS.
- `mongodb`: MongoDB as a single-node replica set (the daemon uses change streams, which need a replica set). The
  replica set is initiated by the health check on the first start. From the host, connect with
  `mongodb://localhost:27017/?directConnection=true`.
- `mongo-seed`: inserts example configuration (`docker/mongo/seed.js`) once: a generic SCPI multimeter, a Tinkerforge
  stack with a Humidity Bricklet 2.0 and a LabNode, all on the node `a4777632-3de5-4682-a0a7-3f86d879c74d`. Existing
  documents are not changed.
- `mosquitto`: an MQTT broker that allows anonymous access (`docker/mosquitto/mosquitto.conf`).
- `fake-publisher` (profile `demo`): publishes random data in the format of the daemon for the example sensors, so the
  live plots can be tried without hardware.
- `kraken` (profile `daemon`): the Kraken sensor daemon with the example configuration. Without the hardware it only
  reports connection errors, but it shows how configuration changes reach the daemon.

```bash
docker compose up --build                   # web interface, MongoDB with example data, Mosquitto
docker compose --profile demo up --build    # ... plus random live data
docker compose --profile daemon up --build  # ... plus the sensor daemon
docker compose exec kraken-webui python manage.py createsuperuser
docker compose down -v                      # stop and delete all data (user database, MongoDB)
```

The container runs as UID 5556, so the mounted source tree must be readable by all users. Commands that write to the
source tree (e.g. `makemigrations`) are best run outside the container or with `docker compose exec -u root`.

The mounted source tree replaces the application directory of the image, including the QED logos downloaded by the
image build. Run `sync-git-assets` on the host once (see [Sync GitHub Assets](#sync-github-assets)), so that the
logos are part of the source tree.

Run the tests in the development container:

```bash
docker compose exec -e COVERAGE_FILE=/tmp/.coverage kraken-webui sh -c "coverage run manage.py test && coverage report"
```

### Without Docker

Install the project locally. The `--group` parameter requires [pip >= 25.1](https://ichard26.github.io/blog/2025/04/whats-new-in-pip-25.1/):

```bash
python -m pip install --require-hashes -r requirements.txt
python -m pip install --group dev -e .
pre-commit install  # Install pre-commit hooks
```

Fetch the release assets (the QED logos, see [Sync GitHub Assets](#sync-github-assets)) and
[collect the static files](https://docs.djangoproject.com/en/6.0/ref/contrib/staticfiles/). Run both commands from
the project directory. `collectstatic` can be skipped when the env variable `DJANGO_DEBUG=true` is set, or when the
server is started with `python manage.py serve --reload`: both serve the static files directly from `static/`, so new
and changed files work at once:

```bash
sync-git-assets
python manage.py collectstatic --noinput  # only required without DJANGO_DEBUG=true and without serve --reload
```

Start MongoDB and Mosquitto, e.g. with `docker compose up mongodb mongo-seed mosquitto`, then run the server with
`python manage.py serve`, which starts uvicorn (the live data needs ASGI). Put the variables in a `.env` file next to
`manage.py` (see `.env.example`):

```bash
DJANGO_DEBUG=true
DJANGO_DATABASE_PATH=data/webui.sqlite3
CONFIG_DATABASE_HOST=mongodb://localhost:27017/?directConnection=true
MQTT_HOST=localhost
```

A variable set in the environment, e.g. with `export`, wins over `.env` and stays set in that shell, so a later change
in `.env` has no effect until it is removed with `unset`. In debug mode the startup log tells where `DJANGO_DEBUG` is
set. Then:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py serve --reload
```

`serve` listens on `UVICORN_HOST`:`UVICORN_PORT` (default `127.0.0.1:8000`), also when they are set in `.env`;
`--host` and `--port` override them. Started directly (`uvicorn config.asgi:application`), uvicorn binds its port
before the web interface has read `.env`, so a port set in `.env` has no effect there; add
`--log-config config/uvicorn_logging.json` to give uvicorn's own lines the time and format of the others.

`--reload` only watches the Python packages of the project, not a virtual environment, `node_modules` or `data/` in
the working directory. It uses `watchfiles` from the `dev` group, which waits for file change notifications; without
it, uvicorn polls every file four times a second, which keeps the CPU busy.

### Tests and Linters

100 % test coverage is enforced (`pyproject.toml`). The tests do not need MongoDB or an MQTT broker (MongoDB is
replaced by `mongomock`). Run the test suite locally without requiring fetched release assets:

```bash
coverage run manage.py test --exclude-tag build-only && coverage report
isort --check-only config core configdb topology realtime web service
black --check config core configdb topology realtime web service
pylint config core configdb topology realtime web service
mypy config core configdb topology realtime web service
```

The tests tagged `build-only` check that the release assets configured in `pyproject.toml` exist. They run in the
CI and the Docker build after `sync-git-assets`; locally, run `sync-git-assets` first to include them
(`coverage run manage.py test`).

The browser JavaScript has its own unit tests, also with 100 % line, branch and function coverage (`package.json`).
They run with Node 22 and jsdom. Node is only needed for these tests, not for running the web interface:

```bash
npm ci
npm test
```

## Sync GitHub Assets

The QED logos are not part of the repository, but release assets of the private repository
[Quantum-Electronic-Devices/Logos](https://github.com/Quantum-Electronic-Devices/Logos), in the version pinned in
`.logos_version`. `sync-git-assets` (installed with the project) downloads the assets configured in `pyproject.toml`
into `static/` (ignored by git). Run it from the project directory, and again whenever a version file changes (the
"Update statics" workflow bumps them). The Docker build runs it by itself.

```bash
sync-git-assets --list
sync-git-assets
```

To add another asset, add a new source under `[tool.git_assets.sources.<name>]` in `pyproject.toml`, create a matching
version file like `.<name>_version`, then run:

```bash
sync-git-assets <name>
```

### Private Repositories

- By default, `sync-git-assets` reads a token from `GITHUB_TOKEN`.
- If `GITHUB_TOKEN` is unset, it falls back to `gh auth token` when the [GitHub CLI](https://cli.github.com/) is
  installed and authenticated (`gh auth login`). The fallback can be disabled in `pyproject.toml` with
  `github_token_use_gh_cli_fallback = false` under `[tool.git_assets]`.
- The token must have at least read access to the private source repositories (for classic PATs: `repo` scope; for
  fine-grained PATs: repository `Contents: Read`).

```bash
gh auth login
sync-git-assets

# Optional override with an explicit token:
export GITHUB_TOKEN=<token-with-read-access>
sync-git-assets
```

In GitHub Actions, the secret `QED_LOGO_PA` is passed as `GITHUB_TOKEN` to the steps that run `sync-git-assets`.

## Docker Image

The `Dockerfile` has the following targets:

- `prod` (default): Alpine Linux with Python from the Alpine repositories, a virtual environment without pip, the
  hash-pinned dependencies and the collected static files. The build runs the test suite with the coverage gate in a
  separate stage (`test`) against a copy of the virtual environment, so the test dependencies never reach the image.
- `dev`: the development image with the `dev` dependency group, started with `python manage.py serve --reload`, so
  `UVICORN_PORT`/`UVICORN_HOST` also work from a `.env` file in the mounted source tree.

The build downloads the QED logos and needs a token with read access to the Logos repository as the build secret
`GITHUB_TOKEN` (Docker Compose passes `GITHUB_TOKEN` from the environment):

```bash
export GITHUB_TOKEN="$(gh auth token)"
docker build --secret id=GITHUB_TOKEN,env=GITHUB_TOKEN --target prod -t kraken-webui:prod .
docker run --rm -p 127.0.0.1:8000:8000 -e DJANGO_SECURE_COOKIES=false kraken-webui:prod
```

## Dependencies

Version ranges are declared in `pyproject.toml`. The Docker images install the exact, hash-checked versions listed
in `requirements.txt`, so a build cannot pick up a package file that was not reviewed.

`requirements.txt` is kept up to date automatically: the "Update requirements" workflow regenerates the file with the
newest versions `pyproject.toml` allows and opens a pull request when something changed. It runs whenever
`pyproject.toml` changes on the default branch (for example after a Dependabot pull request was merged), once a day
for new releases within the existing ranges, and on demand from the Actions tab.

After changing the dependencies in `pyproject.toml` yourself, regenerate the file in the same pull request with
[uv](https://docs.astral.sh/uv/):

```bash
python -m pip install --group lock
scripts/update-requirements.sh
```

The image build runs `pip check` and fails if `requirements.txt` does not satisfy `pyproject.toml`.

The models of the configuration database come from the package `kraken-config-models`, which the
[sensor daemon](https://github.com/PatrickBaus/sensorDaemon) publishes in its `models` directory. It is not on PyPI:
`pyproject.toml` pins it to the source archive of a release (git tag) of the daemon, and `requirements.txt` pins the
hash of that archive. Dependabot does not update such a pin. Instead, the "Update config models" workflow checks daily
for a new release of the daemon and keeps a pull request open, that moves the pin to it. To do it by hand:

```bash
scripts/update-config-models.sh          # the latest release of the daemon
scripts/update-config-models.sh 5.4.0    # a given release
```

It changes the tag in `pyproject.toml` and in the mypy hook of `.pre-commit-config.yaml`, and regenerates
`requirements.txt`.

## License

This project is licensed under the GPL v3 license - see the [LICENSE](LICENSE) file for details.

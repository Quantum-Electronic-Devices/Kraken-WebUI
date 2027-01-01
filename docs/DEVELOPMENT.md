# Development

For the deployment and the configuration, see the [README](../README.md).

## Project structure

- `config/`: Django settings, URL routing and the ASGI entry point
- `core/`: shared views (health check), API helpers and the management commands (`serve`)
- `configdb/`: the configuration editor (MongoDB of the daemon)
- `topology/`: the topology graph
- `realtime/`: the MQTT subscriber, the live data stream and the WebSocket endpoint (Django Channels)
- `service/`: the admin settings (connection settings, user management) and the effective settings
- `web/`: the page shells; the pages are filled by the JavaScript modules in `static/js/pages/` from the JSON API
- `templates/`, `static/`: HTML templates and static assets
- `docker/`: support files of the image (entrypoint, health check) and of the development stack

## Setup

Python 3.13 or newer. The `--group` parameter requires pip 25.1 or newer:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements.txt
python -m pip install --group dev -e .
pre-commit install
npm ci             # Prettier, ESLint (pre-commit hooks) and the JavaScript tests
sync-git-assets    # the QED logos, see below
```

Put the settings in `.env` next to `manage.py` (see `.env.example`), then create the user database and start the
server:

```bash
cat > .env <<'EOF'
DJANGO_DEBUG=true
CONFIG_DATABASE_HOST=mongodb://localhost:27017/?directConnection=true
MQTT_HOST=localhost
EOF
python manage.py migrate
python manage.py createsuperuser
python manage.py serve --reload
```

- MongoDB and Mosquitto: `docker compose up mongodb mosquitto kraken`, see below.
- `DJANGO_DEBUG=true` and `serve --reload` serve the static files from `static/`, so `collectstatic` is not needed.
- `serve` listens on `UVICORN_HOST`:`UVICORN_PORT` (default `127.0.0.1:8000`); `--host` and `--port` override them.
- A variable set in the environment (e.g. with `export`) wins over `.env`.
- `serve --reload` restarts the server when the code or `.env` changes. `UVICORN_HOST` and `UVICORN_PORT` need a new
  start of the command.

## Development stack (Docker Compose)

`docker-compose.yml` starts the web interface (`dev` image target, source tree mounted, reloads on changes) at
<http://localhost:8000>, MongoDB as a single-node replica set, Mosquitto and the sensor daemon, which creates the empty
configuration database. The build needs the token for the logos (see below) in `GITHUB_TOKEN`:

```bash
export GITHUB_TOKEN="$(gh auth token)"
docker compose up --build                   # web interface, MongoDB, Mosquitto, sensor daemon
docker compose --profile demo up --build    # ... plus random live data
docker compose exec kraken-webui python manage.py createsuperuser
docker compose down -v                      # stop and delete all data (user database, MongoDB)
```

The mounted source tree replaces the application directory of the image, including the logos: run `sync-git-assets`
on the host once. The container runs as UID 5556, so run commands that write to the source tree (e.g.
`makemigrations`) on the host or with `docker compose exec -u root`.

## Tests and linters

100 % test coverage is enforced, for Python (`pyproject.toml`) and for the browser JavaScript (`package.json`). The
tests need neither MongoDB nor an MQTT broker.

```bash
coverage run manage.py test --exclude-tag simulation && coverage report
isort --check-only config core configdb topology realtime web service
black --check config core configdb topology realtime web service
pylint config core configdb topology realtime web service
mypy config core configdb topology realtime web service
npm test
npx prettier --check .
npx eslint .
```

The tests tagged `build-only` check that the logos exist. Without the logos, skip them with
`manage.py test --exclude-tag build-only`.

## QED logos

The logos are release assets of the private repository
[Quantum-Electronic-Devices/Logos](https://github.com/Quantum-Electronic-Devices/Logos), in the version pinned in
`.logos_version`. `sync-git-assets` (installed with the project, or `python -m core.git_assets`) downloads the assets
configured under `[tool.git_assets]` in `pyproject.toml` into `static/` (ignored by git). Run it from the project
directory, and again whenever `.logos_version` changes.

It takes the token from `GITHUB_TOKEN`, else from the [GitHub CLI](https://cli.github.com/) (`gh auth token`). The
token needs read access to the repository (classic: the scope `repo`; fine-grained: `Contents: Read`). In GitHub
Actions, the secret `QED_LOGO_PA` is passed as `GITHUB_TOKEN`.

## Docker image

The `Dockerfile` has two targets: `prod` (default), which only builds if the test suite passes, and `dev`. The build
downloads the logos and needs the token as the build secret `GITHUB_TOKEN`:

```bash
export GITHUB_TOKEN="$(gh auth token)"
docker build --secret id=GITHUB_TOKEN,env=GITHUB_TOKEN --target prod -t kraken-webui:prod .
docker run --rm -p 127.0.0.1:8000:8000 -e DJANGO_SECURE_COOKIES=false kraken-webui:prod
```

## Dependencies

Version ranges are declared in `pyproject.toml`; `requirements.txt` holds the exact, hash-checked versions the image
installs. The "Update requirements" workflow regenerates it and opens a pull request. After changing the dependencies
in `pyproject.toml` yourself, regenerate it in the same pull request:

```bash
python -m pip install --group lock
scripts/update-requirements.sh
```

The models of the configuration database come from the package `kraken-config-models` of the
[sensor daemon](https://github.com/PatrickBaus/sensorDaemon). It is not on PyPI: `pyproject.toml` pins it to the
source archive of a release of the daemon. The "Update config models" workflow keeps a pull request open that moves
the pin to the latest release. To do it by hand:

```bash
scripts/update-config-models.sh          # the latest release of the daemon
scripts/update-config-models.sh 5.4.0    # a given release
```

The sign-in puzzles use the WebAssembly file of [HashWX](https://github.com/tevador/hashwx), which is part of this
repository (`static/vendor/hashwx/`). `.hashwx_version` pins its release, the commit and the SHA-256 of the file. The
"Update HashWX" workflow opens a pull request for a new release. To build it by hand (needs Docker):

```bash
scripts/update-hashwx.sh              # the pinned release, fails if the result is another file
scripts/update-hashwx.sh --upgrade    # move the pin to the newest release
```

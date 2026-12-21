![Lacus Logo](logos/1_horizontal/png/LACUS_horizontal-color.png?raw=true "Logo")

# Lacus

A capturing system using playwright, as a web service.

## Programmatic interactive sessions

Install Lacus using the instructions below. To exercise the API from Python,
install a version of PyLacus with `client.interactive_capture()` support.

Set `"allow_interactive": true` in `config/generic.json` and restart the
web service and capture workers. The default is off. Any client with access
to enqueue can open a session when enabled. Restrict access to trusted
clients, use HTTPS across networks and keep the same persistent secret key
on all API workers. Forward the `X-Lacus-Session` header in both directions
and keep it out of access logs. Allow time for synchronous commands in your
web server and proxy timeouts, including a few seconds of overhead.

1. Send `POST /enqueue` with `{"url":"https://example.org/","interactive":true}`.
   Save the JSON UUID and use the returned `X-Lacus-Session` header on every
   subsequent request for that UUID, including status and results. PyLacus
   handles this automatically when you reuse the same client.
2. Poll `GET /interactive/{uuid}` until the status changes from `starting`
   to `ready`. Each open session occupies a capture slot.
3. Send `POST /interactive/{uuid}/batch` with 1–32 ordered commands, for example
   `{"commands":[{"action":"get_html"},{"action":"screenshot_element","selector":"h1"}]}`.
   Each entry in `results` contains a `result`, with `encoding` set to `base64`
   for binary data. The first command ID identifies the batch in the reply.
   Send a single click as `{"commands":[{"action":"click","selector":"h1","x":10,"y":12}]}`.
   Offsets use CSS pixels from the top left of the element PNG. Only the
   client contacts its analysis service. See `PyLacus/examples/interactive_capture.py`.
4. Send `POST /interactive/{uuid}/finish` to capture the current page. Wait
   for `stopped`, then read `GET /capture_result/{uuid}`. To cancel a queued or
   active job, send `POST /interactive/{uuid}/abort`. Terminal states
   `aborted`, `expired` and `error` have an error result.

Programmatic sessions use a single page with depth zero and run headless by
default. Xpra uses the separate, mutually exclusive `remote_headfull` option.
The session lifetime includes browser startup, client analysis and finalization.
It is limited by `general_timeout_in_sec` and the server's `max_capture_time`.
Each command has a `timeout_ms` of 1–60000 (default 10000). The overall batch
deadline includes queue time and is the smaller of the sum of those timeouts
and the top-level `timeout_ms` (default and maximum 60000).

An invalid batch returns HTTP 400 before any command runs. All command IDs are
reserved on submission, including the ones after a failed step. Reusing an ID
in another batch returns HTTP 409. When execution fails, the response contains
`failed_index` (zero-based), `error` and the completed `results`. HTTP 422 indicates
an action error and HTTP 504 indicates a timeout. No subsequent command runs
after the failed step. No rollback occurs. If the reply was lost, inspect the
page before repeating any side effects.

This API replaces the draft `/action` route. Update the client, API and worker
together after draining any existing interactive sessions.

# Install guide with Docker or Podman

**This install method is not very well supported, use only if you know what you're doing, and are ready to debug issues you may encounter**

To run lacus using docker or podman you need docker installed or podman and podman-compose:

```
podman-compose build # or docker compose build
podman-compose up # or docker compose up
# go to http://localhost:7100/
```

# Install guide

## System dependencies

You need poetry installed, see the [install guide](https://python-poetry.org/docs/). The [poetry shell plugin](https://github.com/python-poetry/poetry-plugin-shell) is not strictly required, but will make your life easier. You can install it [this way](https://github.com/python-poetry/poetry-plugin-shell?tab=readme-ov-file#installation).

## Prerequisites

> Lacus supports valkey or redis, but valkey is prefered now due to the change of license. So we will use valkey below, but as of now, redis also works.

### Installing valkey

System dependencies:

```bash
sudo apt-get update
sudo apt install build-essential
# To run the tests
sudo apt install tcl
```

You need to have valkey cloned and installed in the same directory you clone the lacus repository in:
`lacus` and `valkey` must be in the same directory, and **not** `valkey` cloned in the `lacus` directory.

```bash
git clone https://github.com/valkey-io/valkey.git
```

Compile valkey:

```bash
cd valkey
git checkout 8.0
make
# Optionally, you can run the tests:
make test
cd ..
```

## Installation

Clone this repository if you haven't done it already:

```bash
git clone https://github.com/ail-project/lacus.git
```

The directory tree must look like that:

```
.
├── valkey  => cloned valkey
└── lacus => cloned lacus
```

From the `lacus` directory, run:

```bash
poetry install
```

Install the system dependencies required by playwright (will call sudo):

```bash
poetry run playwright install-deps
# for pydub:
sudo apt install ffmpeg libavcodec-extra
```

Initialize the `.env` file:

```bash
echo LACUS_HOME="`pwd`" >> .env
```

Initialize the config and install playwright browsers:

```bash
poetry run update --init
```

It will launch the instance if you answer yes to the "restart" question.

## Configuration

Edit the config file `config/generic.json`, and configure it accordingly to your needs.

# Usage

Start the tool (as usual, from the directory):

```bash
poetry run start
```

You can stop it with

```bash
poetry run stop
```

With the default configuration, you can access the web interface on `http://0.0.0.0:7100`,
where you will find the API and can start playing with it.

## Running as a systemd service

Sample units are in `etc/systemd/system/`. Each component runs as its own unit, so systemd can restart it on its own, and `lacus.service` ties them together:

| Unit | Runs |
| --- | --- |
| `lacus.service` | Nothing itself: it starts, stops and restarts the units below. `poetry run update` restarts this unit (`systemd_service_name` in `config/generic.json`). |
| `lacus-backend.service` | valkey (or redis), in the foreground. The other units wait until it answers. |
| `lacus-website.service` | The API (gunicorn). |
| `lacus-capture-manager.service` | The capture manager and its browsers. |
| `lacus-tactus.service` | Optional: Tactus, for interactive captures. |
| `lacus-wireproxy.service` | Optional: the wireproxy manager, if `wireproxy_path` is set. |

Copy the samples to `/etc/systemd/system/` without the `.sample` suffix and replace every `<...>` placeholder. Then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable lacus.service
# Optional: enable only the ones you use; once enabled they are part of lacus.service.
sudo systemctl enable lacus-tactus.service      # if allow_remote_headed is true
sudo systemctl enable lacus-wireproxy.service   # if wireproxy_path is set
sudo systemctl start lacus.service
```

Choose the two memory caps deliberately:

- `--maxmemory` in `lacus-backend.service`: capture results stay in the cache for `expire_results` seconds, so the cache grows with your capture rate times that window. Without a cap it can reach tens of GB, and the kernel's OOM killer then picks it, taking all of Lacus down.
- `MemoryMax` in `lacus-capture-manager.service` (60% of RAM by default): one browser tab can use many GB on some pages. The cap makes the kernel kill that tab rather than something else on the host.

Day to day, use `systemctl status 'lacus*'`, `journalctl -u 'lacus*'` and `sudo systemctl restart lacus`. Do not use `poetry run start` or `poetry run stop` on a host managed this way: `start` launches a second copy of every component outside systemd.

# Maintenance

## Annoying repetitive log entries

If you have recurring messages like the ones below you can remove the uuid from the queue as follows. Note that it is probably due to an unclean stop of lacus and they will be removed automatically after a while

```
2023-11-17 08:00:59,936 LacusCore WARNING:[ef7f653d-4cfd-4e7b-9b91-58c9c2658868] Attempted to clear capture that is still being processed.
2023-11-17 08:01:00,939 LacusCore WARNING:[ef7f653d-4cfd-4e7b-9b91-58c9c2658868] Attempted to clear capture that is still being processed.
2023-11-17 08:01:01,941 LacusCore WARNING:[ef7f653d-4cfd-4e7b-9b91-58c9c2658868] Attempted to clear capture that is still being processed.
2023-11-17 08:01:02,944 LacusCore WARNING:[ef7f653d-4cfd-4e7b-9b91-58c9c2658868] Attempted to clear capture that is still being processed.
2023-11-17 08:01:03,947 LacusCore WARNING:[ef7f653d-4cfd-4e7b-9b91-58c9c2658868] Attempted to clear capture that is still being processed.
...
```

While valkey is running connect to it via its socket and zrem then entry.

```
ail@ail-tokyo:~$ cd lacus/
ail@ail-tokyo:~/lacus$ ../valkey/src/valkey-cli -s cache/cache.sock
valkey cache/cache.sock> zrem lacus:ongoing ef7f653d-4cfd-4e7b-9b91-58c9c2658868
(integer) 1
valkey cache/cache.sock>
```

## Error mentioning missing system dependencies

On an initial install, we tell you to run `playwright install-deps`. After updating an existing lacus instance, you may have to do that again if new ones are required by playwright. This call isn't executed automatically because it will use `sudo` and if the user requires a password, it will block the update script.

It that's the case, run the following command from the lacus directory:

``` bash
poetry run playwright install-deps
```

# Interactive sessions (xpra)

Lacus supports interactive capture sessions powered by [xpra](https://xpra.org). In an interactive session the browser is displayed inside a virtual X display managed by xpra. You can connect to it via a browser-based HTML5 client, interact with the page (log in, solve CAPTCHAs, etc.), and finalize the capture once the page is in the desired state.

## Additional system dependencies

On Ubuntu 24.04 or more recent (preferably, stick to LTS releases), add the xpra.org repository and install the dependencies:

```bash
curl -s https://xpra.org/gpg.asc | sudo apt-key add -
echo "deb https://xpra.org/ `lsb_release -c -s` main" | sudo tee /etc/apt/sources.list.d/xpra.list
sudo apt update
sudo apt install xpra xvfb xpra-html5
```

> **Warning:** On desktop systems, installing xpra enables and starts a
> system-wide xpra service and socket. These are not needed by Lacus (which
> manages its own per-session xpra servers) and should be disabled:
>
> ```bash
> sudo systemctl disable --now xpra-server.socket
> ```

## Implementation details

Each interactive capture starts its own short-lived xpra server bound to a private unix socket. Lacus remains the captures controller: it enqueues interactive captures, reports session state, and accepts the final `finish` signal. The Lacus interactive interface (nicknamed tactus), proxies `/interactive/<uuid>/view/` traffic to the matching xpra socket so you can view the HTML5 client in a browser, inside an iFrame.

This keeps the project boundaries:

- `LacusCore` owns interactive session lifecycle and xpra transport details.
- `lacus` exposes the API.
- Tactus handles end-user browser traffic for the HTML5 client.

By default, Tactus listens on `127.0.0.1:7101` and serves `/interactive/<uuid>/view/`, including the nested xpra transport under `/interactive/<uuid>/view/session/`.

The bundled wrapper assumes a same-origin deployment for its own UI assets and uses view-local convenience endpoints under `/interactive/<uuid>/view/` for status polling and `finish`. Those Tactus-local wrapper endpoints proxy to the Lacus API routes such as `GET /interactive/<uuid>` and `POST /interactive/<uuid>/finish`, so Flask remains the source of truth while the browser keeps a same-origin path for the panel controls.

## Configuration

You need to configure the key `remote_headed_settings` in `config/generic.json`.

```json
  "remote_headed_settings": {
      "allow_remote_headed": true,
      "tactus_listen_ip": "127.0.0.1",
      "tactus_listen_port": 7101,
      "backend_type": "xpra",
      "public_base_url": "http://127.0.0.1:7101"
  }
```
Set `allow_remote_headed` to true to enable the interactive interface, `tactus_listen_ip` and `tactus_listen_port` are the settings so lacus can connect to tactus.

`public_base_url` is the base URL you'll use to open the interactive page. It is what the user will get when they request the interactive page.

Sample reverse-proxy configurations are available in:

- `/etc/nginx/lacus.conf.sample`
- `/etc/apache2/lacus.conf.sample`

These examples route only `/interactive/<uuid>/view/` to Tactus and send the rest of the API traffic to the main Lacus application. The bundled wrapper uses Tactus-local helper endpoints under `/interactive/<uuid>/view/` for its panel controls, and those helpers proxy to the canonical Lacus API routes for session metadata and `finish`.

For systemd deployments, enable the optional Tactus unit (see [Running as a systemd service](#running-as-a-systemd-service)):

- `/etc/systemd/system/lacus-tactus.service.sample`

For supervisord deployments, a sample configuration that includes Tactus is available in:

- `/supervisord/supervisord-tactus.conf.sample`

The internal xpra unix sockets are not meant to be exposed directly to end-users.

## Usage

Enqueue an interactive capture (or use PyLacus):

```bash
UUID=$(curl -s -X POST http://localhost:7100/enqueue \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com", "remote_headfull": true, "general_timeout_in_sec": 600}')
echo "Session UUID: $UUID"
```

Poll until the session status is `ready`. Possible status values are
`starting`, `ready`, `capture_requested`, `stopped`, `expired`, and `error`.

```bash
curl -s http://localhost:7100/interactive/$UUID
# {"status": "ready", "view_url": "http://127.0.0.1:8080/interactive/<uuid>/view/", ...}
```

If `view_url` is present, open it in a browser to interact with the page. When ready, trigger the capture:

```bash
curl -s -X POST http://localhost:7100/interactive/$UUID/finish
```

Retrieve the result (poll until status is not `"unknown"`):

```bash
curl -s http://localhost:7100/capture_result/$UUID
```

## Third-party integration

### Architectural note

Tactus exists to make interactive sessions testable and deployable without turning the main Lacus web app into a full HTML5/WebSocket proxy. If you already have a third-party application (e.g. LookyLoo, AIL, Pandora) that fronts Lacus, that application can provide the same `/interactive/<uuid>/view/` route itself and proxy to the Lacus-managed unix socket instead of using Tactus.

### Integration steps

If a third-party application fronts Lacus, this is the approach to use:

- `GET /interactive/<uuid>` on Lacus returns session state plus an optional deployment-facing `view_url`.
- The third-party app serves `/interactive/<uuid>/view/` to end-users.
- The wrapper page, if used, may expose same-origin helper routes under `/interactive/<uuid>/view/`, but those helpers should proxy to the canonical Lacus API routes (`GET /interactive/<uuid>` and `POST /interactive/<uuid>/finish`) rather than reimplementing the control plane.
- That route must proxy both HTTP and WebSocket traffic to the xpra server bound to the session's internal unix socket.
- The raw unix socket path should stay internal to trusted infrastructure. It should not be exposed to normal end-users.

The bundled `tactus` sidecar is a reference implementation.

### Example deployment

One clean deployment model is:

- `lacus.service` and its components run the main Lacus control-plane service on `127.0.0.1:7100`
- `lacus-tactus.service` runs Tactus on `127.0.0.1:7101`
- nginx listens on the host-facing interface and routes:
  - `/interactive/<uuid>/view/` to `127.0.0.1:7101`
  - everything else to `127.0.0.1:7100`

Then enable both units and start Lacus. Once enabled, Tactus is part of `lacus.service`, so starting, stopping or restarting `lacus.service` covers it too:

```bash
sudo systemctl enable lacus.service lacus-tactus.service
sudo systemctl start lacus.service
```

Finally, install the nginx sample and adjust `server_name`, TLS, and any access-control rules as needed for your environment.

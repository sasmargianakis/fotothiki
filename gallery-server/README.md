# Fotothiki gallery server

A small web server that hosts photo galleries for the Fotothiki desktop app. The app uploads a gallery
(three JPEG sizes per photo) through a private API. The people you share it with open a link,
`https://<your host>/g/<slug>`, to look at the photos and download them, one at a time or all as a zip.
Each gallery has an expiry date and is deleted after it.

It is one process: Python 3.12, Starlette, uvicorn, zipstream-ng and the standard library's sqlite3.
It serves plain HTTP and expects a reverse proxy in front of it to provide HTTPS. The API contract is in
[API.md](API.md).

## Privacy: read this first

- **Anyone who has a gallery link can view and download its photos.** There are no accounts and no
  passwords for viewers.
- A link contains an 11-character random slug (letters and digits, about 65 bits, made with Python's
  `secrets`). It cannot be guessed in practice, and the pages are marked `noindex` and `robots.txt`
  disallows everything. But anyone you send the link to can pass it on, and links in chat or e-mail may
  be stored or scanned by those services.
- So send links only to the people who should see the photos, and use a short expiry. Expired galleries
  are deleted, not just hidden.
- The upload key (below) is a different thing: it lets the app create, change and delete galleries.
  Keep it secret.

## Quick start with Docker Compose and Caddy

This layout runs the gallery server and Caddy, which gets and renews the HTTPS certificate. Point a DNS
name (here `galleries.example.com`) at the machine first, and open ports 80 and 443.

1. Create a folder with these files next to a copy of this directory (the `build: .` line below assumes
   `docker-compose.yml` is in this directory; adjust the path if you keep it elsewhere).

2. Make the upload key and keep it in an env file that is not part of any repository or image:

   ```sh
   umask 077
   echo "UPLOAD_KEY=$(openssl rand -hex 32)" > gallery.env
   ```

   `openssl rand -hex 32` gives 64 characters. The server needs at least 32; with a shorter or missing
   key the API answers 503 (the viewer pages still work).

3. `docker-compose.yml`:

   ```yaml
   services:
     gallery:
       build: .
       restart: unless-stopped
       env_file: gallery.env              # UPLOAD_KEY=...
       environment:
         PUBLIC_BASE_URL: https://galleries.example.com
         TRUSTED_PROXY_IPS: 172.30.10.0/24    # the proxy network below, and only that
         SITE_NAME: Example Photos
         TZ: Europe/Berlin
       volumes:
         - ./data:/data
       networks: [web]

     caddy:
       image: caddy:2
       restart: unless-stopped
       ports: ["80:80", "443:443"]
       volumes:
         - ./Caddyfile:/etc/caddy/Caddyfile:ro
         - caddy_data:/data
       networks: [web]

   networks:
     web:
       ipam:
         config:
           - subnet: 172.30.10.0/24

   volumes:
     caddy_data:
   ```

4. `Caddyfile`:

   ```
   galleries.example.com {
       request_body {
           max_size 64MB
       }
       reverse_proxy gallery:8080
   }
   ```

   Caddy sets `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host` itself. A full-size upload is at most 60 MB, so the proxy must allow bodies of 64 MB. With nginx that is
   `client_max_body_size 64m;` plus `proxy_pass http://gallery:8080;` and the usual `proxy_set_header`
   lines for `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`; Traefik needs nothing extra beyond a
   router and a service pointing at port 8080 (add a buffering middleware if you limit body size).

5. Start it and check it:

   ```sh
   docker compose up -d --build
   curl https://galleries.example.com/healthz        # prints: ok
   ```

   The first start creates `./data` and gives it to uid 10001 (see Storage).

### Why PUBLIC_BASE_URL and TRUSTED_PROXY_IPS

- `PUBLIC_BASE_URL` is the address the server puts in every link it gives out (the `url` of each
  gallery). Set it to the exact public address, with `https://`, no path and no trailing slash. When it
  is not set, links are built from the request's own scheme and `Host` header, which a client can
  influence, and the server logs a warning at start-up.
- `TRUSTED_PROXY_IPS` lists the addresses (comma-separated, CIDR ranges allowed) from which the server
  believes the `X-Forwarded-*` headers. It is passed to uvicorn's `--forwarded-allow-ips`. The default is
  `127.0.0.1`, which is right only when the proxy runs on the same host network as the server. In the
  Compose example the proxy is another container, so the example fixes the network's subnet and trusts
  exactly that subnet. Never use `*` unless the server's port is reachable only by your proxy.
- Publish the gallery container's port only to the proxy network (as the example does: no `ports:` on
  `gallery`). Do not expose port 8080 to the internet.

## Upload key

Generate it with `openssl rand -hex 32` (at least 32 characters are required). Put it in an environment
file or a secret that only the server and you can read (as `gallery.env` above, mode 600). Do not put it in
the image, in `docker-compose.yml`, or in a repository; this directory's `.dockerignore` and a `.gitignore`
entry for `*.env` keep it out. To change it, edit the file, restart the container and enter the new key in
the app.

## Connect the Fotothiki app

In the app, open Shared galleries and choose Connect. Enter the address (`https://galleries.example.com`)
and the upload key. The app uses `GET /api/v1/status` to check the connection.

## Storage

Everything the server keeps is under `/data` in the container (`DATA_DIR`). Mount one folder or volume
there.

- `galleries.sqlite3` (plus `-wal`/`-shm` files while it runs): the list of galleries, photos and counters.
  Small.
- `photos/<slug>/{full,view,thumb}/<name>`: the JPEG files. Large.
- `photos/.incoming/`: uploads in progress; leftovers older than a day are removed.

What to back up: the database is what you cannot rebuild; the photos exist in the desktop app's library
and can be uploaded again, so you may leave them out of backups. For a consistent copy of the database,
stop the container briefly or use `sqlite3 galleries.sqlite3 ".backup copy.sqlite3"`.

Disk sizing: per photo, the `full` file (up to 60 MB, usually 3 to 15 MB at 3840 px), plus about 0.5 MB
for the `view` and `thumb` files. Multiply by the photos in galleries alive at the same time. The app
shows free space from `GET /api/v1/status`.

File ownership: the server runs as uid/gid 10001. The entrypoint starts as root only to create
`/data/photos/.incoming` and give `/data`, `photos`, `.incoming` and the database files to 10001, then
drops to that user with `setpriv`. If you start the container as a non-root user (`user:` in Compose),
make the data folder writable by that user yourself.

## Expiry and deletion

- Each gallery has an `expires_on` date. It is visible through the whole of that day and gone from the
  start of the next day, by the clock in the server's time zone (`TZ`, default UTC). Set `TZ` to your
  own zone so "the whole day" means your day.
- Gone means that the page, the photos and the zip answer as if the gallery never existed (a "These photos
  are no longer here" page, 404). That is true immediately, whether or not the files have been removed yet.
- A cleanup runs at start-up and then every hour inside the server process. It deletes the files and the
  database row of every expired gallery. A gallery deleted from the app is removed at once the same way.
- If files cannot be removed (permissions, a busy disk), the gallery stays marked as deleted and invisible,
  and every hourly cleanup tries again until the files are gone. The database row is removed only after
  that. A failed attempt is logged as a warning.
- Upload leftovers in `photos/.incoming` older than 24 hours are removed by the same cleanup.
- Run one server process only (the container does); the cleanup is a task inside it.

## Settings

All settings are environment variables.

| Variable | Meaning | Default |
|---|---|---|
| `UPLOAD_KEY` | Key the app sends as `Authorization: Bearer`. At least 32 characters; otherwise the API answers 503 (pages still work). | none |
| `PUBLIC_BASE_URL` | Public address used in every link the server hands out, like `https://galleries.example.com`. `http`/`https` with a host, no path or query; `https` required except for `localhost` and `127.0.0.1`. A bad value stops the server at start-up. Unset: links come from the request and a warning is logged. | empty |
| `TRUSTED_PROXY_IPS` | Addresses or CIDR ranges, comma-separated, whose `X-Forwarded-*` headers are believed. Read by `entrypoint.sh` and passed to `uvicorn --forwarded-allow-ips`. | `127.0.0.1` |
| `DATA_DIR` | Database and photos. | `/data` |
| `SITE_NAME` | Shown in capitals at the top of every page. | `Galleries` |
| `SITE_TAGLINE` | Small grey line under it. | empty |
| `CONTACT_EMAIL` | "Email us" button on the "no longer here" page. Empty: no button. | empty |
| `TZ` | IANA time zone (for example `Europe/Berlin`) for expiry and dates. | `UTC` |
| `PORT` | Port to listen on inside the container. | `8080` |

## Health and status

- `GET /healthz` answers `ok` without a key. The image's `HEALTHCHECK` uses it.
- `GET /api/v1/status` (with the key) returns the API version, bytes used by photos, free bytes on the data
  disk and the number of live galleries.

## Upgrading

```sh
git pull                              # or unpack the new release over this directory
docker compose build --pull gallery
docker compose up -d gallery
```

The data in `/data` is kept; the server upgrades its own database when needed. Take a copy of
`galleries.sqlite3` first if you want a way back.

The image is built `FROM` an exact tag, `python:3.12.16-slim-trixie`, and the Python packages are pinned in
`requirements.txt`, so a rebuild gives the same software until you change them. To pick up security fixes,
choose a newer tag (see the Python page on Docker Hub), edit the `FROM` line in `Dockerfile`, update the
pins in `requirements.txt` if you want newer packages, run the tests, and rebuild with `--pull`.

## Run without Docker, and run the tests

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
UPLOAD_KEY=$(openssl rand -hex 32) DATA_DIR=./data PUBLIC_BASE_URL=http://localhost:8080 \
  .venv/bin/uvicorn gallery_server.app:app --port 8080
```

Run like this, uvicorn trusts `X-Forwarded-*` headers only from `127.0.0.1` (its default). Set
`FORWARDED_ALLOW_IPS` or pass `--forwarded-allow-ips` if your proxy is elsewhere.

## Licence

GPL-3.0-or-later. The licence text and the third-party notices for the whole project are in the
repository root; the packages in this server's image are listed in [THIRD-PARTY.md](THIRD-PARTY.md).

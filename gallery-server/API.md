# Gallery server: the contract

The gallery server holds the photos the app shares and shows them to clients. The app is its only
writer. This file is the contract between the two; change both sides together.

## Words

- **Gallery:** a set of photos behind one link, `https://<host>/g/<slug>`. Its **slug** is 11 random
  characters from `[A-Za-z0-9]` (about 65 bits), made with `secrets`. The slug is also its id in the API.
- **Photo:** one picture in a gallery, known by its **name** (`DSC03075.jpg`): unique within the gallery,
  1–120 characters from `[A-Za-z0-9 ._()+-]`, ending in `.jpg`, not starting with `.`. Every photo has
  three files, all JPEG, all made by the app:
  - `full`: the file clients download (3840 px long edge, or the photo's full size), at most 60 MB;
  - `view`: what the page shows when a photo is opened, 2048 px long edge;
  - `thumb`: what the grid shows, 640 px long edge.
  A photo is shown only once all three are there.
- **Expiry:** each gallery has `expires_on`, a date (`YYYY-MM-DD`). It can be seen up to the end of that
  day in the server's time zone (`TZ`, default `UTC`) and is gone from the start of the next
  day. Gone means: every page and file answers as if it never existed (the "no longer here" page), and
  the files and the record are deleted by the sweep, which runs at start-up and then every hour.
  If the files cannot be removed, the gallery stays marked as deleted (and invisible) and the sweep retries
  until they are gone.

## Settings (environment)

| Variable | Meaning | Default |
|---|---|---|
| `UPLOAD_KEY` | The key the app sends. At least 32 characters. Unset: the API answers 503. | — |
| `DATA_DIR` | Where the database and photos live. | `/data` |
| `SITE_NAME` | Shown at the top of every page, in capitals. | `Galleries` |
| `SITE_TAGLINE` | Small line under the name. Empty: none. | empty |
| `CONTACT_EMAIL` | Shown as an "Email us" button on the "no longer here" page. Empty: no button. | empty |
| `TZ` | Time zone for expiry and dates. | `UTC` |
| `PORT` | Port to listen on. | `8080` |
| `PUBLIC_BASE_URL` | Public address used in every link the server hands out. `http(s)://host[:port]`, no path; https unless localhost. Invalid: the server does not start. | empty |
| `TRUSTED_PROXY_IPS` | Addresses/CIDRs whose `X-Forwarded-*` headers are believed (`entrypoint.sh` → `--forwarded-allow-ips`). | `127.0.0.1` |

## Storage

- `DATA_DIR/galleries.sqlite3`: galleries and photos (small; backed up).
- `DATA_DIR/photos/<slug>/{full,view,thumb}/<name>`: the files (large; left out of backups).
- Uploads are written to `DATA_DIR/photos/.incoming/` and renamed into place, so a half-sent file is never
  served. Leftovers there older than a day are removed by the sweep.

## The app's API

Every call sends `Authorization: Bearer <UPLOAD_KEY>`; a wrong or missing key is 401. Bodies are JSON
(`application/json; charset=utf-8`) unless said otherwise. Errors are `{"error": "<plain English sentence>"}`
with a 4xx/5xx status. Dates are `YYYY-MM-DD`, times ISO 8601 with offset.

- `GET /api/v1/status` → `{"version": "1", "used_bytes": int, "free_bytes": int, "galleries": int}`
  (`used_bytes`: photo files; `free_bytes`: free space on the disk holding `DATA_DIR`).
- `POST /api/v1/galleries` with `{"title": str (1–120 chars), "date_from": date, "date_to": date,
  "expires_on": date}` → 201 with the gallery (below).
- `GET /api/v1/galleries` → `{"galleries": [gallery, ...]}`, newest first, without `photos`.
- `GET /api/v1/galleries/<slug>` → the gallery with `"photos": [{"name", "taken_at", "bytes", "complete"}]`.
- `PATCH /api/v1/galleries/<slug>` with any of `title`, `date_from`, `date_to`, `expires_on` → the gallery.
- `DELETE /api/v1/galleries/<slug>` → 204. The gallery is gone at once; its files are removed immediately, or by the sweep's retry if the
  storage failed.
- `PUT /api/v1/galleries/<slug>/photos/<name>/<kind>` (`kind` is `full`, `view` or `thumb`), body = the
  raw JPEG, `Content-Type: image/jpeg`, header `X-Taken-At: <ISO time>` (optional; used for order).
  Replaces the file if it is there. Optional header `X-Edition: <16-32 lowercase hex characters>`, the same
  value on all three kinds of one version of a photo: the files are kept apart (`<kind>/<name>.g<edition>`)
  and the photo shown changes to the whole new edition in one step, when the third kind has arrived, so a
  visitor never gets a mix of old and new files, and an interrupted upload leaves the old edition as it was.
  `complete` in the answer is then true only for the file that completes the edition. The files of a replaced
  edition are removed by the sweep a day later. Without the header the file is written in place as before
  (older apps); sending one that way to a photo with an edition first returns the photo to plain files. 413 over 60 MB, 415 if the body does not start with a JPEG marker
  (`FF D8 FF`). → 200 `{"name", "kind", "bytes", "complete"}`.
- `DELETE /api/v1/galleries/<slug>/photos/<name>` → 204; 500 if its files could not be removed (the photo
  is then still listed; try again).

A gallery is `{"slug", "url", "title", "date_from", "date_to", "expires_on", "created_at", "photos_count"
(complete photos only), "bytes" (all its files), "views", "zip_downloads", "photo_downloads",
"cover": name or null (the first complete photo in order)}`. `url` is `PUBLIC_BASE_URL` + `/g/<slug>`. When
`PUBLIC_BASE_URL` is unset it is built from the request's own scheme and `Host` as Starlette reports them
(uvicorn applies `X-Forwarded-Proto` only from `TRUSTED_PROXY_IPS`), and a warning is logged at start-up.

Unknown or gone slug: 404 `{"error": "No such gallery."}`.

## The clients' pages

No key. Every answer carries `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`; pages also
have `<meta name="robots" content="noindex,nofollow">`. `GET /robots.txt` disallows everything.
Photos and pages carry `Cache-Control: private, max-age=3600` so a shared cache (a CDN) keeps no copy.

- `GET /g/<slug>`: the gallery page. Counts one view (not for `HEAD`). Photos in `taken_at` order, then by
  name. Plain HTML with its CSS and a little JavaScript inline; nothing loaded from other sites.
- `GET /g/<slug>/thumb/<name>`, `/g/<slug>/view/<name>`: the images, `image/jpeg`.
- `GET /g/<slug>/full/<name>`: the file, `Content-Disposition: attachment; filename="<name>"`. Counts one
  photo download.
- `GET /g/<slug>/all.zip`: every complete photo's `full` file in one zip, stored (not compressed: JPEGs do
  not shrink), streamed as it is read, with a `Content-Length` worked out in advance so browsers show
  progress. It is built at the moment of the request from each photo's shown edition, so it never holds an old and a new file of the same photo. ZIP64 when needed (over 4 GB or 65 535 files). File name `<title> <date>.zip`. Counts one
  zip download.
- Gone or unknown slug: the "no longer here" page with status 404 (`/g/...` paths) or 404 plain text for
  the image paths.
- `GET /healthz` → `ok`.

Layout and words: name and tagline
top left, "Download all · 380 MB" top right (bottom on a phone), the title, the date ("Wednesday 3
December 2026", or "28–30 November 2026"), "· 128 photos", and "These photos are here until 3 January
2027. Download the ones you want to keep." A 5-column grid on a computer, 3 square columns on a phone.
Opening a photo shows `view` large with the count ("7 / 128"), arrows (and ←/→, Esc), a Download button
(`full`), and swipe on touch screens. On a phone the button reads "Save to Photos" and uses the Web Share
API with the file when the browser offers it (`navigator.canShare({files})`), else a plain download.

## The container

- One image from `python:3.12.16-slim-trixie` (pinned). Starlette, uvicorn and zipstream-ng, pinned. No
  Pillow: the app makes every JPEG.
- No `VOLUME` line in the Dockerfile: the data folder is mounted at `/data` by whoever runs it.
- A mounted folder is often created owned by root, so the entrypoint starts as root, makes `DATA_DIR`,
  `DATA_DIR/photos` and the database files belong to uid/gid 10001, and drops to that user with `setpriv`
  before starting the server. It runs as root only for that.
- Listens on `PORT` (8080) and passes `TRUSTED_PROXY_IPS` to uvicorn. Has a `HEALTHCHECK` on `/healthz`.
  One process; the sweep is a background task inside it, so no cron is needed.
- The reverse proxy must allow request bodies of 64 MB (a `full` file is at most 60 MB) and wait long
  enough between reads for a streaming zip. See README.md for a complete example.

# Private service operations

Build from repository root with `docker build -f web-app/Dockerfile -t fotothiki-web:local .`.
Push an immutable version to your private registry only when approved. The lock targets Linux amd64 and Python 3.13.
Install the web lock separately from gallery test dependencies in a dedicated environment.
Deploy the image by its registry digest (`image@sha256:...`), never by a tag. Verify the
deployed digest matches the tested registry artifact and retain the previous digest for
rollback. Run it as one web service on port 8080, single replica, with `/data` mounted.
Prepare the private owner data directory with uid 10001, mode 0700. Set secrets in your
hosting panel or orchestrator, never the image or Compose text. No public container ports. Use a separate tunnel route to
the loopback upstream, Cloudflare Access with an owner allowlist and HTTPS. Disable edge
caching. Expose no alternative origin. Keep the existing public gallery route independent.

## Pillow security backport

Use the web image for deployment. Installing the lock file alone gives the original Pillow
13.0.0 wheel. The image rebuilds only its ImageMath extension with
[Pillow's fix](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08)
for [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9).
The Docker build checks the source archive hash and tests both corrected operations.

When a fixed Pillow wheel ships, update the web lock and hash, remove the temporary build
stage, patch and version guard, and keep the arithmetic checks. Rebuild and run the web checks
below. The Android build applies the same patch to its own Pillow (`mobile/app/build_pillow.py`);
update both together. The desktop apps use the original wheel and never call ImageMath.

## Restore drill

Stop the owner app to quiesce SQLite. Back up the entire owner mount except cache and
scratch. Preserve the environment separately in a secret store. Restore into an empty
private mount with the same ownership. Test first with disposable credentials and storage.
Invalidate sessions, verify library identity and pending jobs before allowing writes.
Rollback with the prior image and matching pre-upgrade backup. Do not replay old jobs
against live storage without reconciling published galleries.

## Owner setup and recovery

Run `python owner.py` privately on a trusted console. Store OWNER_HASH and optionally
OWNER_TOTP in the secret store. Add the latter to the authenticator as a time-based key.
Never put the seed in chat, logs or source. Test a code before enabling public routing.
For recovery, restrict ingress, rotate the password and replace the seed from the trusted
administrative console. To disable the factor remove OWNER_TOTP. Restart after changes.
Remove owner.sqlite while stopped to revoke all sessions before restoring any old credentials.
Set OWNER_ORIGIN to the exact HTTPS origin without trailing slash. Supply ACCESS_ISSUER
(https://TEAM.cloudflareaccess.com), ACCESS_AUD and OWNER_EMAIL
(several addresses of the same owner by commas). Require signed assertions.
Standalone requires both ACCESS_MODE=standalone and ALLOW_STANDALONE=yes. Use only behind independent protection. Login limits use signed identity claims or the direct standalone peer. Forwarded addresses are ignored.

## Storage and publisher

Use a fresh private volume for each library. Set LIBRARY_ID to library_id from the
existing .fotothiki-storage/format.json after verification on the trusted desktop.
Set STORAGE_JSON to one JSON object. The following examples contain placeholders.

```json
{"kind":"sftp","server":"host","port":22,"folder":"library","user":"account","password":"replace","fingerprint":"SHA256:replace"}
{"kind":"sftp","server":"host","port":22,"folder":"library","user":"account","key":"OpenSSH private key, newlines as \\n","known_hosts":"host ssh-ed25519 replace"}
{"kind":"s3","server":"https://endpoint","bucket":"bucket","region":"region","folder":"prefix","user":"access-id","password":"replace"}
{"kind":"webdav","server":"https://host/library/","user":"account","password":"replace"}
```

Obtain the SFTP host fingerprint independently. Restrict storage access to this library.
The service reads originals and sync history. Editing requires writes for sidecars,
derivatives and its own logs. Test on a disposable copy before granting write access.
Set CACHE_BYTES for evictable server copies (default 2000000000). Reserve extra space
for SQLite, temporary renders, pending changes and jobs. Use a volume quota and monitor
both /data and container scratch space. Cache eviction never removes library records.
Never delete viewer or drafts to clear cache. Back up pending drafts including their
source files. Exclude only temporary working-* directories under viewer/drafts.

Set GALLERY_URL to the existing public gallery origin and GALLERY_KEY to its upload
key (32+ characters). Keep public and private data mounts separate. Do not rotate
the existing shared key without coordinating desktop clients. The worker starts with
the app, resumes queued and running jobs, and verifies originals before publishing.
Use Shared to review skipped paths, retry failures, extend expiry or revoke links.
If a job says “check galleries”, inspect the public server list before submitting
again. An interrupted create can leave an empty gallery. Revoke it if necessary.
Published copies are public to anyone with the link. Treat access logs as sensitive.

## Desktop handoff

Use a separate service token permitted only for /desktop/* through Access. Supply
the matching signed common_name as ACCESS_SERVICE and the service audience in DESKTOP_ACCESS_AUD
(defaults to ACCESS_AUD when both routes share one Access application). Set DESKTOP_KEY to an
independent random token of 32+ characters. Forward Authorization and the Access
assertion to the service. Verify the service identity cannot open owner pages.

Connect desktop to the public gallery as usual. In Share → Web settings enter
the private HTTPS origin, the local folder matching the root on storage, Access
client ID and secret, and the share key. These use Fotothiki's secret store.
Choose Web server for a new gallery. Wait for acceptance before shutting down.
If versions differ, sync and retry. If acceptance is uncertain, check Shared first.
Adding to an existing gallery uses This computer. A manifest above the 2 MB
request limit must be split or sent locally. Rotate keys on both sides to revoke
the desktop connection.

## Upgrade and verification

1. Record the current image digest and configuration. Restrict ingress, drain jobs
   and resolve pending saves. Stop the service and take the backup described above.
2. Run the new image against isolated staging with its own storage and gallery.
   Never attach a production backup to a worker with live credentials in staging.
   Test health, rejected anonymous access, owner login, browse, edit, desktop
   readback, export, interrupted sharing, downloads, revoke and logout.
3. After approval, roll out one instance. Verify the DNS, TLS and Access policy
   of the private address, test an existing shared gallery link,
   and verify tablet and phone Home Screen sessions. Check no private responses are
   cached at the edge. Keep debug and request logging off.
4. On failure block ingress and stop both processes. Save the failed volume for
   reconciliation. Restore the previous image and matching data while offline.
   Reconcile sync log cursors, pending edits and published jobs before restarting.
   Restoring SQLite does not undo remote writes. Never roll back the public gallery
   or the original library as part of this procedure.

## Local evidence and repeatable checks

From the repository root use a disposable virtual environment with the repository
test dependencies, web-app/requirements.txt, gallery-server/requirements.txt and
Playwright with its Linux Chromium headless shell installed. Run web tests separately
from desktop collection. The network checks need Docker and the test images described
in tests/storage_servers.py. Check the skip count before reporting coverage.

```sh
export PYTHONPATH="$PWD/src:$PWD/mobile/app/android/app/src/main/python:$PWD/tests:$PWD/web-app"
python -m pytest -q -rs web-app/checks
python web-app/checks/benchmark.py
docker build -t foto24:test -f web-app/Dockerfile .
python web-app/checks/container_smoke.py
python web-app/checks/container_recovery.py
bash web-app/restore-test.sh
node --check web-app/static/app.js
QT_QPA_PLATFORM=offscreen python -m pytest -q tests/test_web_share.py tests/test_galleries_ui.py tests/test_gallery_core.py
```

The smoke check streams a synthetic storage snapshot into a network-disabled container.
It checks uid, display, edit publication and WebP export. The browser check uses a
temporary local HTTPS listener. The gallery test starts a disposable loopback server.
These checks do not exercise public DNS, real Access tokens, production credentials,
the owner's sync history or hardware-specific browser behaviour.

## Revocation and recovery

Account offers local logout, revocation of all Fotothiki browser sessions, and a
separate [Cloudflare Access logout](https://developers.cloudflare.com/cloudflare-one/access-controls/access-settings/session-management/)
on the current device when Access is enabled. Rotate desktop credentials independently.
A visible browser checks session validity every 30 seconds and on return to the tab.
Already downloaded files cannot be recalled.

Revoke all covers the displayed jobs and links. Review any unresolved cancellations
against the public gallery list before declaring success. A lost create response may
leave an empty gallery, never photos. Shared lists it with 0 photos. Revoke it there.
Three interrupted publication attempts at the same photo lead to a failed job.
Manual retry restarts the budget. A changed crop requires confirmation to reuse the
accepted edits. Discard removes local work only. Resolve any discrepancy between a
remote sidecar and sync history before discarding an interrupted write.

### Rebuilding after desktop 2.5.0

Keep release-2.5.0 (5c738de) for desktop provenance. Its web recipe predates
the ImageMath backport. Build from the reviewed web tree containing the
pillow-fix stage, its patch and both arithmetic assertions. Run the pin
checks, container smoke test and health probe as uid 10001. Gunicorn's
unused control socket is disabled because the container has no writable home.
Record the reviewed commit and registry digest separately before deployment.

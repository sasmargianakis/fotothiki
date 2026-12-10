# Security policy

## Reporting a vulnerability

Please report security problems **privately by e-mail** to **admin@guru-host.co.uk**. Do not open a public
issue, pull request or discussion for a security problem, and do not post details elsewhere until a fix is
available.

In your e-mail, please include:

- what is affected: the desktop app, the gallery server, or the packaging, and the version;
- your system (Linux distribution or macOS version; AppImage, pip or macOS app);
- what you found and why you think it is a security problem;
- steps to reproduce it, or a small proof of concept;
- what an attacker could achieve (for example "read the backup password", "overwrite a photo");
- whether you have told anyone else, and whether you want to be credited.

Do not send real photos, real passwords or keys. Use test data.

## What is in scope

- The desktop app, in `src/fotothiki`.
- The gallery server, in `gallery-server/`, and its container image.
- The packaging: the AppImage, the macOS app, the wheel and the build scripts in `packaging/`.

Areas that matter most:

- **Credentials:** how the backup password and the gallery upload keys are stored and passed to other
  programs (the macOS Keychain, the Linux Secret Service, and the plain file fallback in the settings
  folder).
- **SSH host verification:** the first-connection key check and the refusal when a saved key changes, for
  Backup and Sync.
- **Share links and the gallery server:** access to galleries, the upload key, redirects, the handling of
  proxy headers, and deleting expired galleries.
- **File operations that could lose photos:** moving, renaming, importing, Delete, and Sync with its holding
  folder.
- **Reading files:** crashes or code execution from a crafted image or sidecar file.
- **Downloads:** the face model download and its checksum, and the pinned build tools.

Out of scope: a gallery link that someone passed on (anyone with a link can view the gallery, by design);
the contents of a gallery server you run without HTTPS; problems that need an attacker who already controls
your user account or your computer; the security of restic, Unison, OpenSSH, Qt and other third-party
software themselves (report those to their projects, but do tell us if Fotothiki uses them unsafely);
the unsigned status of the macOS app, which is documented.

## Supported versions

Only the latest release is supported. Security fixes are made in the latest release and are not
backported. Version 1.x was private and is not supported.

## What to expect

Reports are read by a person and answered as soon as is practical. Fotothiki is a small project, so no
response time is promised here. If a report is valid, the aim is to fix it,
publish a release and describe the problem in the changelog. We will tell you what we decide, and will
credit you if you wish.

Please allow reasonable time for a fix before you publish anything about the problem. If you have not had
a reply after a few weeks, send a short reminder.

# Third-party software in the gallery-server image

The Fotothiki gallery server is GPL-3.0-or-later. The image built from `Dockerfile` also contains the
software below. It was listed from inside the built image (`importlib.metadata`), so the versions are the
ones pinned in `requirements.txt` plus what they pull in. The licence column is each package's own
metadata; the full texts are in the packages' `*.dist-info` folders inside the image.

zipstream-ng is licensed LGPL-3.0-only. It is used unmodified, as a normal installed dependency
(`pip install`), and can be replaced by any other build of the same version.

## Base image

`python:3.12.16-slim-trixie` (Docker Official Image: CPython 3.12.16, PSF-2.0, on Debian 13 "trixie").
Debian packages in it carry their own licences, in `/usr/share/doc/<package>/copyright` inside the image.

## Python packages in the image

| Name | Version | Licence | Project URL |
|---|---|---|---|
| anyio | 4.16.0 | MIT | https://github.com/agronholm/anyio |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click |
| h11 | 0.16.0 | MIT | https://github.com/python-hyper/h11 |
| idna | 3.21 | BSD-3-Clause | https://github.com/kjd/idna |
| pip | 25.0.1 | MIT | https://pip.pypa.io/ |
| starlette | 1.10.0 | BSD-3-Clause | https://github.com/Kludex/starlette |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| uvicorn | 0.55.0 | BSD-3-Clause | https://github.com/Kludex/uvicorn |
| zipstream-ng | 1.9.3 | LGPL-3.0-only | https://github.com/pR0Ps/zipstream-ng |

`pip` comes with the base image. Test-only packages (pytest, httpx and their dependencies, in
`requirements-dev.txt`) are not in the image.

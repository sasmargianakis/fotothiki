"""Settings read from the environment (see API.md)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

MIN_KEY_LENGTH = 32
LOCAL_HOSTS = ("localhost", "127.0.0.1")


class SettingsError(ValueError):
    """A setting has a value the server cannot start with."""


def clean_base_url(value: str) -> str:
    """Validates PUBLIC_BASE_URL: http(s) with a host, no path, query or fragment; https unless local.
    Returns it without a trailing slash. Empty means "not set"."""
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        parts.port  # raises ValueError when the port is not a number
    except ValueError:
        raise SettingsError(f"PUBLIC_BASE_URL is not a valid URL: {raw!r}") from None
    if parts.scheme not in ("http", "https") or not host:
        raise SettingsError("PUBLIC_BASE_URL must be an http or https URL with a host, "
                            "like https://galleries.example.com")
    if parts.username is not None or parts.password is not None:
        raise SettingsError("PUBLIC_BASE_URL must not contain a user name or password.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SettingsError("PUBLIC_BASE_URL must be only the scheme, host and port: no path, "
                            "query or fragment.")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise SettingsError("PUBLIC_BASE_URL must use https (http is allowed only for "
                            "localhost and 127.0.0.1).")
    return f"{parts.scheme}://{parts.netloc}"


@dataclass
class Settings:
    upload_key: str = ""
    data_dir: Path = Path("/data")
    site_name: str = "Galleries"
    site_tagline: str = ""
    contact_email: str = ""
    tz: str = "UTC"
    public_base_url: str = ""

    def __post_init__(self):
        self.public_base_url = clean_base_url(self.public_base_url)

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            upload_key=env.get("UPLOAD_KEY", ""),
            data_dir=Path(env.get("DATA_DIR") or "/data"),
            site_name=env.get("SITE_NAME") or "Galleries",
            site_tagline=env.get("SITE_TAGLINE", ""),
            contact_email=env.get("CONTACT_EMAIL", "").strip(),
            tz=env.get("TZ") or "UTC",
            public_base_url=env.get("PUBLIC_BASE_URL", ""),
        )

    @property
    def key_ok(self) -> bool:
        return len(self.upload_key) >= MIN_KEY_LENGTH

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "galleries.sqlite3"

    @property
    def photos_dir(self) -> Path:
        return self.data_dir / "photos"

    @property
    def incoming_dir(self) -> Path:
        return self.photos_dir / ".incoming"

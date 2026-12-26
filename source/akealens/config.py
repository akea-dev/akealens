"""Infrastructure settings and environment defaults for the local NVR."""
from .runtime_settings import FACTORY
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Mapping

from .crypto import Vault, VaultError


class SettingsError(ValueError):
    pass


def _flag(environ, name, default=False):
    value = environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _non_negative(environ, name, default, cast):
    try:
        value = cast(environ.get(name) or default)
    except ValueError as err:
        raise SettingsError(f"{name} must be a number") from err
    if not math.isfinite(value) or value < 0:
        raise SettingsError(f"{name} cannot be negative")
    return value


def _int(environ, name, default):
    try:
        return int(environ.get(name) or default)
    except ValueError as err:
        raise SettingsError(f"{name} must be a number") from err


@dataclass(frozen=True)
class Settings:
    public_url: str = ""
    secret_key: str = ""
    encryption_key: str = ""
    data_dir: Path = Path(".")
    allow_private_hosts: bool = False
    trusted_proxy_hops: int = 0
    storage_local_root: str = ""
    local_keep_days: int = FACTORY['local_keep_days']          # 0 = keep forever (global)
    local_quota_gb: float = FACTORY['local_quota_gb']         # 0 = unlimited (global)
    daily_export_enabled: bool = FACTORY['daily_export_enabled']
    disk_min_free_gb: float = FACTORY['disk_min_free_gb']     # below this the page warns everybody and the oldest local videos go; 0 = off
    quarantine_keep_days: int = 0  # explicit opt-in; 0 retains recovery data
    quarantine_quota_gb: float = 0
    ping_history: bool = FACTORY['ping_history']
    @property
    def local_root(self):
        """Where videos kept on the server go (existing archive namespace and camera subfolders)."""
        return self.storage_local_root or str(self.data_dir / "videos")

    @classmethod
    def from_env(cls, environ: Mapping[str, str]):
        encryption_key = environ.get("ENCRYPTION_KEY", "")
        secret_key = environ.get("SECRET_KEY", "")
        proxy = (environ.get("TRUSTED_PROXY_IP") or "").strip()
        return cls(
            public_url=(environ.get("PUBLIC_URL") or "").rstrip("/"),
            secret_key=secret_key,
            encryption_key=encryption_key,
            data_dir=Path(environ.get("DATA_DIR") or "."),
            ping_history=_flag(environ, "PING_HISTORY", FACTORY['ping_history']),
            allow_private_hosts=_flag(environ, "ALLOW_PRIVATE_HOSTS"),
            trusted_proxy_hops=_int(environ, "TRUSTED_PROXY_HOPS", int(proxy not in ("", "0"))),
            storage_local_root=environ.get("STORAGE_LOCAL_ROOT", ""),
            local_keep_days=_non_negative(environ, "LOCAL_KEEP_DAYS", FACTORY['local_keep_days'], int),
            local_quota_gb=_non_negative(environ, "LOCAL_QUOTA_GB", FACTORY['local_quota_gb'], float),
            daily_export_enabled=_flag(environ, "DAILY_EXPORT_ENABLED", FACTORY['daily_export_enabled']),
            quarantine_keep_days=_non_negative(environ, "QUARANTINE_KEEP_DAYS", 0, int),
            quarantine_quota_gb=_non_negative(environ, "QUARANTINE_QUOTA_GB", 0, float),
            disk_min_free_gb=_non_negative(environ, "DISK_MIN_FREE_GB", FACTORY['disk_min_free_gb'], float),
        )

    def validate_for_web(self):
        """Local accounts are always enabled; secrets are mandatory at startup."""
        if not self.encryption_key or not self.secret_key:
            raise SettingsError("ENCRYPTION_KEY and SECRET_KEY are required")
        try:
            Vault(self.encryption_key)
        except VaultError as err:
            raise SettingsError("ENCRYPTION_KEY is not a valid key") from err

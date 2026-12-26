"""Resolve installation defaults once, before opening the database or starting workers."""
from dataclasses import replace
import ipaddress
import logging
import os
from pathlib import Path
import secrets
import tempfile
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import SettingsError
from .crypto import Vault


def installation_keys(settings):
    if settings.secret_key or settings.encryption_key:
        # External keys are a pair. Never mix them with auto-generated keys.
        settings.validate_for_web()
        return settings

    root = settings.data_dir
    path = root / "installation.key"
    try:
        root.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(path):
            if any(root.glob("tapo.db*")):
                raise SettingsError("Existing database without keys. Restore installation.key "
                                    "or supply the original SECRET_KEY and ENCRYPTION_KEY.")
            # Publish only a complete file. Concurrent initializers use the winner's keys.
            with tempfile.NamedTemporaryFile(dir=root, suffix=".key", delete=False) as tmp:
                name = tmp.name
                try:
                    tmp.write(f"{secrets.token_hex(32)}\n{Vault.generate_key()}\n".encode())
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    try:
                        os.link(name, path)
                    except FileExistsError:
                        pass
                finally:
                    os.unlink(name)
        if path.is_symlink() or path.is_symlink() or not path.is_file():
            raise SettingsError("Expected a regular installation.key file")
        secret, encryption = path.read_text(encoding="ascii").splitlines()
        if len(secret) != 64 or len(bytes.fromhex(secret)) != 32:
            raise ValueError
        result = replace(settings, secret_key=secret, encryption_key=encryption)
        result.validate_for_web()
        return result
    except SettingsError:
        raise
    except (ValueError, OSError) as err:
        raise SettingsError("Cannot create or read installation.key. Check data permissions "
                            "or restore the original file from backup.") from err


def configure_lan(env):
    address = env.get("LAN_IP", "").strip()
    if not address:
        return
    try:
        ip = ipaddress.IPv4Address(address)
        if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            raise ValueError
    except ValueError as err:
        raise SettingsError("LAN_IP must be the Docker host's LAN IPv4 address") from err
    if not env.get("GO2RTC_LAN_IP"):
        env["GO2RTC_LAN_IP"] = address
    if not env.get("ONVIF_WEBHOOK_BASE_URL"):
        port = env.get("ONVIF_WEBHOOK_PORT") or "8081"
        env["ONVIF_WEBHOOK_BASE_URL"] = f"http://{address}:{port}"


def host_zone(localtime=None, zones=Path("/usr/share/zoneinfo")):
    # A read-only Docker bind mount loses the original zoneinfo symlink name.
    # Mount separately so Docker cannot obscure Debian's Etc/UTC symlink target.
    if localtime is None:
        mounted = Path("/run/host-localtime")
        localtime = mounted if mounted.exists() else Path("/etc/localtime")
    if not localtime.is_file():
        return None
    resolved = localtime.resolve()
    if resolved.is_relative_to(zones):
        return str(resolved.relative_to(zones))
    data = localtime.read_bytes()
    if not data.startswith(b"TZif"):
        return None
    # Prefer canonical regions over aliases with identical transition data.
    table = zones / "zone1970.tab"
    canonical = set()
    if table.is_file():
        for line in table.read_text(encoding="utf8").splitlines():
            if line and not line.startswith("#"):
                canonical.add(line.split("\t")[2])
    paths = sorted(zones.rglob("*"), key=lambda p: (str(p.relative_to(zones)) not in canonical, p))
    for path in paths:
        relative = path.relative_to(zones)
        if relative.parts[0] in ("posix", "right") or not path.is_file():
            continue
        if path.stat().st_size == len(data) and path.read_bytes() == data:
            return str(relative)
    return None


def configure_timezone(env):
    zone = env.get("TZ")
    if not zone:
        try:
            zone = host_zone()
        except OSError:
            zone = None
        if not zone:
            logging.warning("Cannot identify host timezone, using UTC. Set TZ explicitly to override.")
            zone = "UTC"
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as err:
        raise SettingsError("TZ must be a timezone name such as Europe/Zurich") from err
    env["TZ"] = zone
    if env is os.environ:
        time.tzset()

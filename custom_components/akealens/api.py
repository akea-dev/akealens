"""Akealens HTTP client. Keep the grant entirely on the HA server."""

import re

from aiohttp import ClientSession, ClientTimeout
from yarl import URL

DOMAIN = "akealens"
TRIGGER_RECORDING = 1  # Capability bit for the recording button only.
CLIP = re.compile(r"(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,1024}")


def normalize_url(value: str) -> str:
    url = URL(value.strip())
    if (
        url.scheme not in {"http", "https"}
        or not url.host or url.user is not None or url.password is not None
        or url.fragment or url.query_string
    ):
        raise ValueError("Invalid server URL")
    return str(url).rstrip("/")


class InvalidGrant(Exception):
    """The token was revoked or does not allow this operation."""


class Client:
    def __init__(self, session: ClientSession, url: str, token: str):
        self.session = session
        self.url = normalize_url(url) + "/api/ha/v1"
        self._auth = {"Authorization": "Bearer " + token.strip()}

    def request(self, path, *, payload=None, byte_range=None, stream=False):
        headers = self._auth.copy()
        if byte_range:
            headers["Range"] = byte_range
        return self.session.request(
            "GET" if payload is None else "POST", self.url + path, headers=headers,
            json=payload, allow_redirects=False,
            timeout=ClientTimeout(total=None if stream else 12, connect=6, sock_read=190 if stream else 20),
        )

    async def fetch(self, path, payload=None):
        async with self.request(path, payload=payload) as response:
            if response.status in (401, 403):
                raise InvalidGrant
            if not 200 <= response.status < 300:
                raise ValueError("Unexpected server response")
            if path.endswith("/snapshot"):
                if response.content_type != "image/jpeg":
                    raise ValueError("Unexpected snapshot type")
                return await response.read()
            if payload is not None and not path.endswith("/webrtc"):
                return None
            data = await response.json()
            if not isinstance(data, dict):
                raise ValueError("Expected an object")
            return data

    async def state(self):
        data = await self.fetch("/state")
        if not data.get("id") or not isinstance(data.get("cameras"), list):
            raise ValueError("Invalid server information")
        cameras = {}
        for camera in data["cameras"]:
            if not isinstance(camera, dict) or not isinstance(camera.get("id"), int):
                raise ValueError("Invalid camera information")
            cameras[camera["id"]] = camera
        data["cameras"] = cameras
        return data

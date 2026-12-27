"""Browse recordings and proxy a permitted MP4 through HA's authenticated HTTP API."""

import re

from aiohttp import ClientError, web

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import BrowseMediaSource, MediaSource, PlayMedia, Unresolvable
from homeassistant.config_entries import ConfigEntryState

from .api import CLIP, DOMAIN, InvalidGrant

DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def cameras(hass):
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state != ConfigEntryState.LOADED:
            continue
        coordinator = entry.runtime_data
        if coordinator.last_update_success:
            for cid, camera in coordinator.data["cameras"].items():
                if camera.get("media"):
                    yield f"{entry.entry_id}/{cid}", coordinator, camera


def lookup(hass, key):
    for candidate, coordinator, camera in cameras(hass):
        if key == candidate:
            return coordinator, camera
    raise ValueError("Unavailable camera")


def node(title, identifier, *, playable=False, children=None):
    return BrowseMediaSource(
        domain=DOMAIN, identifier=identifier, title=title,
        media_class=MediaClass.VIDEO if playable else MediaClass.DIRECTORY,
        media_content_type="video/mp4" if playable else "directory",
        can_play=playable, can_expand=not playable, children=children,
    )


async def async_get_media_source(hass):
    return Archive(hass)


class Archive(MediaSource):
    name = "Akealens"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_browse_media(self, item):
        if not item.identifier:
            return node(self.name, None, children=[
                node(f"{coordinator.config_entry.title} · {camera['name']}", key)
                for key, coordinator, camera in cameras(self.hass)
            ])
        key, _, day = item.identifier.partition("/day/")
        try:
            coordinator, camera = lookup(self.hass, key)
            if day and not DAY.fullmatch(day):
                raise ValueError
            path = f"/cameras/{camera['id']}/recordings"
            data = await coordinator.client.fetch(path + (f"?day={day}" if day else ""))
            if not day:
                children = [node(date, f"{key}/day/{date}") for date in data["days"] if DAY.fullmatch(date)]
            else:
                children = [
                    node(clip["title"], f"{key}/clip/{clip['id']}", playable=True)
                    for clip in data["clips"] if CLIP.fullmatch(clip["id"])
                ]
            return node(day or camera["name"], item.identifier, children=children)
        except (ValueError, KeyError, TypeError, ClientError, TimeoutError, InvalidGrant) as err:
            raise BrowseError("Cannot browse Akealens recordings") from err

    async def async_resolve_media(self, item):
        key, _, clip = (item.identifier or "").partition("/clip/")
        try:
            lookup(self.hass, key)
            if not CLIP.fullmatch(clip):
                raise ValueError
        except ValueError as err:
            raise Unresolvable("Recording unavailable") from err
        # HA signs relative paths for the requesting user when resolving media.
        return PlayMedia(f"/api/{DOMAIN}/{key}/{clip}", "video/mp4")


class ClipView(HomeAssistantView):
    url = "/api/akealens/{entry_id}/{cid}/{clip}"
    name = "api:akealens:clip"
    requires_auth = True

    async def get(self, request, entry_id, cid, clip):
        try:
            coordinator, camera = lookup(request.app[KEY_HASS], f"{entry_id}/{cid}")
        except ValueError as err:
            raise web.HTTPNotFound from err
        if not CLIP.fullmatch(clip):
            raise web.HTTPNotFound
        byte_range = request.headers.get("Range")
        if byte_range and not re.fullmatch(r"bytes=[0-9]{0,20}-[0-9]{0,20}", byte_range):
            raise web.HTTPRequestRangeNotSatisfiable
        path = f"/cameras/{camera['id']}/recordings/{clip}"
        try:
            async with coordinator.client.request(path, byte_range=byte_range, stream=True) as upstream:
                if upstream.status == 416:
                    raise web.HTTPRequestRangeNotSatisfiable
                if upstream.status not in (200, 206):
                    raise web.HTTPNotFound
                headers = {"Content-Type": "video/mp4", "Cache-Control": "private, no-store"}
                for key in ("Accept-Ranges", "Content-Range", "Content-Length"):
                    if key in upstream.headers:
                        headers[key] = upstream.headers[key]
                response = web.StreamResponse(status=upstream.status, headers=headers)
                await response.prepare(request)
                async for chunk in upstream.content.iter_chunked(128 * 1024):
                    await response.write(chunk)
                await response.write_eof()
                return response
        except (ClientError, TimeoutError) as err:
            raise web.HTTPBadGateway from err

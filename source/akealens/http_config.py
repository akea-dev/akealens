"""HTTP buffering and explicit, peer-restricted reverse-proxy trust."""
import ipaddress

from .config import SettingsError
# Keep streamed responses in small RAM buffers. The spill threshold is higher
# than the backpressure threshold plus normal response chunks (8–256 KiB).
# Camera downloads check for cancellation between chunks and use this backpressure.
# One request of lookahead enables waitress.client_disconnected during
# on-demand audio conversion, before the first media byte has been sent.
WAITRESS_OUTPUT = {"outbuf_high_watermark": 512 * 1024, "outbuf_overflow": 4 * 1024 * 1024,
                   "channel_request_lookahead": 1}



def waitress_proxy_options(environ, hops):
    """Trust only a configured individual proxy IP, never a wildcard or subnet.

    Waitress 3.x validates the immediate socket peer, handles the forwarded
    headers itself, and strips all untrusted forwarding headers. Do not apply
    ProxyFix again downstream. Reserve this IP for the reverse proxy.
    """
    proxy = (environ.get("TRUSTED_PROXY_IP") or "").strip()
    if hops < 0:
        raise SettingsError("TRUSTED_PROXY_HOPS cannot be negative")
    if proxy in ("", "0"):
        return {"clear_untrusted_proxy_headers": True}
    if hops < 1:
        raise SettingsError("TRUSTED_PROXY_IP requires TRUSTED_PROXY_HOPS >= 1")
    try:
        addr = ipaddress.ip_address(proxy)
    except ValueError:
        raise SettingsError("TRUSTED_PROXY_IP must be a single literal IP address") from None
    if addr.is_unspecified or addr.is_multicast or '%' in proxy:
        raise SettingsError("TRUSTED_PROXY_IP must be a single unicast IP address")
    return {
        "trusted_proxy": str(addr),
        "trusted_proxy_count": hops,
        "trusted_proxy_headers": {"x-forwarded-for", "x-forwarded-proto", "x-forwarded-host"},
        "clear_untrusted_proxy_headers": True,
    }

"""Constrain the ICE path for a private go2rtc-to-go2rtc federation link.

Gateway offers and local browser offers use separate entry points. The
controller initiates connectivity checks. The edge learns the return path
from ICE instead of dialing addresses supplied by another site.
"""

import ipaddress
import re


def _lines(sdp):
    if not isinstance(sdp, str) or not 0 < len(sdp) <= 65536 or not sdp.isascii():
        raise ValueError("invalid gateway description")
    lines = sdp.replace("\r\n", "\n").rstrip("\n").split("\n")
    if lines[0] != "v=0" or any(not re.fullmatch(r"[a-z]=[ -~]+", line) for line in lines):
        raise ValueError("invalid gateway line")
    return lines


def _without_routes(lines):
    for line in lines:
        if line.startswith(("a=candidate:", "a=end-of-candidates", "a=remote-candidates:")):
            continue
        if line.startswith("o="):
            line = re.sub(r" IN IP[46] [^ ]+$", " IN IP4 0.0.0.0", line)
        if line.startswith("c="):
            line = "c=IN IP4 0.0.0.0"
        if line.startswith("a=rtcp:"):
            line = "a=rtcp:9 IN IP4 0.0.0.0"
        if line.startswith("m="):
            line = re.sub(r"^([a-z]=\w+) [1-9][0-9]* ", r"\g<1> 9 ", line)
        yield line


def local_offer(sdp):
    """Remove browser destinations. ICE learns the address from authenticated checks."""
    return "\r\n".join(_without_routes(_lines(sdp))) + "\r\n"


def gateway_offer(sdp, *, talk=False):
    """Accept the WHEP receive profile or the dedicated talk producer."""
    sections = []
    clean = list(_without_routes(_lines(sdp)))
    for line in clean:
        if line.startswith("m="):
            if not re.fullmatch(r"m=(audio|video) 9 UDP/TLS/RTP/SAVPF [0-9 ]+", line):
                raise ValueError("unsupported gateway media")
            sections.append([line.split()[0][2:]])
        if line in ("a=sendonly", "a=recvonly", "a=sendrecv", "a=inactive"):
            if not sections:
                raise ValueError("unexpected direction")
            sections[-1].append(line[2:])
    expected = [["video", "recvonly"], ["audio", "recvonly"]]
    if talk:
        expected.append(["audio", "sendonly"])
    if sections != expected:
        raise ValueError("unexpected gateway tracks")
    return "\r\n".join(clean) + "\r\n"


def gateway_answer(sdp, address, port=8555):
    """Allow a single preconfigured IPv4/UDP destination in the answer."""
    ip = ipaddress.IPv4Address(address)
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved or not 1 <= port <= 65535:
        raise ValueError("invalid edge endpoint")
    lines = _lines(sdp)
    # Reconstruct the host candidate from local policy, dropping related
    # addresses, other interfaces and optional attributes.
    for line in lines:
        words = line.split()
        if (
            line.startswith("a=candidate:")
            and len(words) >= 8
            and [v.lower() for v in words[1:3]] == ["1", "udp"]
            and words[4:8] == [str(ip), str(port), "typ", "host"]
        ):
            break
    else:
        raise ValueError("configured edge candidate missing")
    result = list(_without_routes(lines))
    if not any(line.startswith("m=") for line in result):
        raise ValueError("missing media")
    # go2rtc puts the selected outbound codec first but advertises unused
    # alternatives too. A second gateway can bind its first viewer to a
    # silent Opus track before the first PCMA packet arrives. Expose only
    # the codec the edge actually sends. Leave the talk receiver untouched.
    starts = [i for i, line in enumerate(result) if line.startswith("m=")]
    for start, end in reversed(list(zip(starts, starts[1:] + [len(result)]))):
        if result[start].startswith("m=audio ") and "a=sendonly" in result[start:end]:
            fields = result[start].split()
            if len(fields) < 4:
                raise ValueError("missing audio payload")
            result[start] = " ".join(fields[:4])

            def selected(line, payload=fields[3]):
                tag = re.match(r"^a=(?:rtpmap|fmtp|rtcp-fb):(\d+)", line)
                return not tag or tag[1] == payload

            result[start + 1 : end] = [v for v in result[start + 1 : end] if selected(v)]
    starts = [i for i, line in enumerate(result) if line.startswith("m=")]
    i = starts[1] if len(starts) > 1 else len(result)
    result[i:i] = [
        f"a=candidate:1 1 udp 2130706431 {ip} {port} typ host",
        "a=end-of-candidates",
    ]
    return "\r\n".join(result) + "\r\n"

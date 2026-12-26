"""Advisory version report. Runs only in CI or on maintainer request."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from urllib.request import urlopen


def version(path, pattern):
    return re.search(pattern, Path(path).read_text()).group(1)


def components():
    for path in ("source/constraints.txt", "source/bootstrap-pip.txt"):
        for line in Path(path).read_text().splitlines():
            if "==" in line:
                name, pin = line.split()[0].split("==")
                yield name, pin, f"https://pypi.org/pypi/{name}/json", ("info", "version")
    yield ("hls.js", version("source/fetch_hls.py", "VERSION = '([^']+)'"),
           "https://registry.npmjs.org/hls.js/latest", ("version",))
    for name, path, pattern, repo in (
        ("go2rtc", "Dockerfile", r"go2rtc:([0-9.]+)", "AlexxIT/go2rtc"),
        ("coturn", "prepare-turn.py", r"coturn:([0-9.]+)", "coturn/coturn"),
        ("Traefik test", "tests/image/single_proxy_smoke.py", r"traefik:v([0-9.]+)", "traefik/traefik"),
    ):
        yield name, version(path, pattern), f"https://api.github.com/repos/{repo}/releases/latest", ("tag_name",)


def check(item):
    name, pin, url, keys = item
    try:
        with urlopen(url, timeout=20) as response:
            value = json.load(response)
        for key in keys:
            value = value[key]
        latest = value.removeprefix("docker/").removeprefix("v").split("-r")[0]
        if not re.fullmatch(r"[0-9][a-zA-Z0-9.+-]*", latest):
            raise ValueError("Unexpected version")
        return name, pin, latest
    except (OSError, ValueError, KeyError):
        return name, pin, None


if __name__ == "__main__":
    print("## Component review")
    print("Differences require compatibility review. No automatic installations or merges.\n")
    print("| Component | Pinned | Published |")
    print("|---|---|---|")
    failed = False
    with ThreadPoolExecutor(max_workers=4) as pool:
        for name, pin, latest in pool.map(check, components()):
            if latest != pin:
                print(f"| {name} | {pin} | {latest or 'lookup failed'} |")
            failed |= latest is None
    if failed:
        raise SystemExit("Incomplete component inventory")

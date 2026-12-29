"""Keep attribution identical while resolving links from each notice location."""
import argparse
from pathlib import Path
import re


def check(path):
    for link in re.findall(r'\]\(([^)]+)\)', path.read_text(encoding="utf-8")):
        if link.startswith(("https://", "http://", "#")):
            continue
        target = path.parent / link.split("#")[0]
        if Path(link).is_absolute() or not target.is_file() or not target.stat().st_size:
            raise SystemExit(f"Broken notice reference in {path}: {link}")


def main():
    args = argparse.ArgumentParser()
    mode = args.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--image", action="store_true")
    options = args.parse_args()
    if options.image:
        check(Path("licenses/THIRD_PARTY_NOTICES.md"))
        return
    root = Path("THIRD_PARTY_NOTICES.md")
    check(root)
    packaged = Path("source/licenses") / root
    expected = (root.read_text(encoding="utf-8")
                .replace("](source/licenses/", "](")
                .replace("](source/", "](../")
                .replace("](Dockerfile)", "](https://github.com/akea-dev/akealens/blob/develop/Dockerfile)"))
    if options.write:
        packaged.write_text(expected, encoding="utf-8", newline="\n")
    if packaged.read_text(encoding="utf-8") != expected:
        raise SystemExit("Run python3 tests/image/notices.py --write and review the diff.")
    check(packaged)


if __name__ == "__main__":
    main()

"""Read the checked-out release identity without network or registry access."""
import argparse
import ast
import json
from pathlib import Path
import re


def single_line(name):
    line, = Path(name).read_text(encoding='utf-8').splitlines()
    return line


def release():
    tag = single_line('RELEASE_TAG')
    number = r'(?:0|[1-9][0-9]*)'
    match = re.fullmatch(rf'v({number}\.{number}\.{number})(?:-(beta|rc)\.([1-9][0-9]*))?', tag)
    if not match:
        raise ValueError('Unsupported release tag')
    version, kind, _ = match.groups()
    build = single_line('BUILD')
    suffix = tag[len(version) + 1:]
    if version != single_line('VERSION') or not re.fullmatch(
            r'[0-9]{2}Q[1-4]\.[1-9][0-9]*' + re.escape(suffix), build):
        raise ValueError('Version or build does not match the release tag')
    init = ast.parse(Path('source/akealens/__init__.py').read_text(encoding='utf-8'))
    for key, expected in [('__version__', version), ('__build__', build)]:
        values = [ast.literal_eval(node.value) for node in init.body if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == key for t in node.targets)]
        if values != [expected]:
            raise ValueError(f'Application {key} disagrees with release metadata')
    labels = re.findall(r'org\.opencontainers\.image\.version="([^"]*)"', Path('Dockerfile').read_text())
    if labels != [tag[1:]]:
        raise ValueError('Dockerfile OCI version disagrees with release metadata')
    return dict(tag=tag, channel=kind or 'latest', prerelease=bool(kind), version=version, build=build)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', action='store_true')
    parser.add_argument('--github-type', action='store_true')
    args = parser.parse_args()
    try:
        plan = release()
    except (SyntaxError, ValueError, OSError) as error:
        parser.error(str(error))
    if args.channel:
        print(plan['channel'])
    elif args.github_type:
        print('true' if plan['prerelease'] else 'false')
    else:
        print(json.dumps(plan, sort_keys=True))

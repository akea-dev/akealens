# Akealens licensing and third-party notices

Akealens as a whole is licensed under [GNU GPL version 3 only](LICENSE). This applies to project code, documentation, tests and project artwork unless indicated otherwise. Changes through 2026-12-25 include the recorder, local camera transports and web interface. Existing third-party rights and notices remain in effect. Retain these notices with copies.

## Included in the source release

| Origin | Use and retained terms |
|---|---|
| [Tapo Uploader](https://github.com/LuigiElleBalotta/tapo-uploader) | Adapted backend, recording, storage and web code. [MIT, Luigi Elle Balotta](source/licenses/tapo-uploader-MIT.txt). |
| [pytapo 3.4.43](https://github.com/JurajNyiri/pytapo/tree/3.4.43) | Adapted camera protocol and transport code in `source/akealens/tapo_local/`. [MIT, Juraj Nyíri](source/licenses/pytapo-MIT.txt). |
| [tapo-v4-protocol](https://github.com/freeKC/tapo-v4-protocol) | Reference implementation used via pytapo in `spake2p.py` and `tpap.py`. [MIT, freeKC](source/licenses/tapo-v4-protocol-MIT.txt). |
| [Material Icons Outlined](https://github.com/google/material-design-icons) | Google LLC, 2019. Unmodified WOFF2 from Tapo Uploader. [Apache License 2.0](source/akealens/static/vendor/material-icons/LICENSE). |
| Historical UI dependencies | The runtime libraries were removed. We retain the MIT notices for possible inherited portions of [Bootstrap 4.3.1](source/licenses/bootstrap-MIT.txt), [jQuery 3.3.1](source/licenses/jquery-MIT.txt), [Popper.js](source/licenses/popper-MIT.txt) and [Now UI Kit 1.3.0](source/licenses/now-ui-kit-MIT.txt). |

## Browser distribution

The footer links to [browser notices and license texts](source/akealens/static/licenses.txt). Keep this file with the scripts, styles and icon font. The local build adds the unmodified browser bundle and upstream license from [HLS.js 1.6.19](https://registry.npmjs.org/hls.js/-/hls.js-1.6.19.tgz) under Apache 2.0. Browser notices also cover video.js, dash.js, vtt.js, utf.js, node-m3u8parse and string-hash. Review both the upstream license and embedded credits when updating the bundle. Keep the editable source available when redistributing modified or minified GPL scripts.

## Installed separately or during local build

* The Python environment and camera worker use the [main requirements](source/requirements.txt), [camera requirements](source/requirements-camera.txt) and [version constraints](source/constraints.txt). The worker imports [python-kasa](https://pypi.org/project/python-kasa/0.10.2/) under GPL-3.0-or-later. Dependencies retain their own licenses.
* The [Dockerfile](Dockerfile) uses the Python slim-trixie image, copies [go2rtc 1.10.0](source/licenses/go2rtc-MIT.txt) and installs Debian packages including FFmpeg. FFmpeg, ffprobe and go2rtc run as separate programs. FFmpeg licensing depends on its build and linked codecs.
* Optional [coturn](https://github.com/coturn/coturn/blob/4.19.2/LICENSE) and [Traefik](https://github.com/traefik/traefik/blob/v3.7.17/LICENSE.md) run separately. Tests may use additional images and browser tooling.

The source archive includes no container images or executables of those programs. For the image distribution review, see docs/DISTRIBUTION.md in the source tree. The image contains these notices and the project license in /app/licenses, Debian copyright files in /usr/share/doc and Python distribution metadata in both site-packages directories. Anyone distributing builds must review the exact artifacts, preserve all required notices and supply corresponding source as applicable. This includes linked libraries and build scripts. Patent licensing is a separate question.

TP-Link and Tapo are third-party marks used to identify compatible products. Akealens is independent and is not affiliated with, endorsed by or sponsored by TP-Link.

# Security policy

## Report a vulnerability privately

Sign in to GitHub and [submit a private vulnerability report](https://github.com/akea-dev/akealens/security/advisories/new). You can also open the repository’s **Security** tab and select **Report a vulnerability**.

Use this channel for suspected unauthorized access to video, audio, camera controls, recordings or credentials. Keep the details out of public issues, pull requests and discussions. If the form is unavailable, open an issue asking for a private contact without describing the vulnerability.

Please include what you can safely share:

- The Akealens version and build shown in the footer, or the commit you tested.
- The affected feature, access level required and whether the deployment uses LAN or remote access.
- Minimal steps to reproduce the problem on a system you control, the expected behavior and the observed impact.

Use synthetic footage and placeholders. Omit passwords, cookies, tokens, private keys, camera URLs, hostnames and identifying images or audio. Do not attach environment files, databases, complete logs or diagnostic bundles.

## Protect an installation

Use [HTTPS](docs/TRAEFIK.md) for browser sessions. Keep camera callbacks, unpublished service ports and the media gateway on their intended private paths. Check the [network diagram](docs/INSTALLATION.md#camera-connectivity) before changing a firewall. For external access follow the [remote deployment guide](TURN-SETUP.md).

Review [camera grants](docs/INSTALLATION.md#camera-permissions-and-default-credentials), [site sharing](docs/FEDERATION.md) and [Home Assistant scopes](docs/HOME-ASSISTANT.md#what-each-permission-provides) separately. Restrict access to the data mount, NAS and [backups](docs/BACKUPS.md). Copies can contain credentials and keys. Test restoration on an isolated system before an upgrade.

<a name="pre-releases"></a>

## Versions and verification

The published [1.0.0 release](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) and development branch can differ. Include the affected version or exact commit in a private report.

During beta and release candidate testing, please check the [latest published pre-release](https://github.com/akea-dev/akealens/releases) if you can do so safely. Reports about older builds are welcome. Include the affected build even if you cannot retest.

Use the private report to coordinate verification and disclosure with the maintainers. Avoid publishing reproduction details while users are still exposed.

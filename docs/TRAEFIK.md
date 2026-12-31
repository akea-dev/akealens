# Akealens behind an existing Traefik proxy

[All guides](README.md) · [Other installations](IMAGES.md) · [Remote access](../TURN-SETUP.md)

Use [compose.traefik.yaml](../compose.traefik.yaml) for a **new 1.1.0 RC1 test installation** on the same Docker host as Traefik. You need Docker Compose v2, a shared Docker network, an HTTPS entry point, a certificate and a DNS name that points to Traefik. The example uses the Traefik file provider. No Docker socket is required in Akealens.

For Stable, use the [1.0.0 Traefik guide](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/TRAEFIK.md). Keep the RC deployment isolated.

For direct HTTP on a trusted LAN use [compose.lan.yaml](../compose.lan.yaml). For existing installations [back up the stopped service](../UPDATE.md) and keep your keys, data mount, network aliases and project name. Do not run a second instance on the same data directory.

## Which address goes where?

Imagine that your server is `192.168.1.50` and you already open other services through Traefik.

- A browser opens `https://camera.example.com`. This is the value for `PUBLIC_URL`.
- Traefik sends the request to `http://akealens:8080` over Docker's shared network. The proxy's own address on that network, for example `172.30.80.10`, goes in `TRUSTED_PROXY_IP`.
- Cameras send motion notifications to the server at `192.168.1.50`. Put that address in `x-lan-ip`.

This setup assumes an existing Traefik file provider. If you only use Docker labels, enable the file provider first or adapt your existing router. Joining the network alone does not create an HTTPS route.

## 1. Check the network

Run `docker network ls` and `docker network inspect traefik` on the Docker host. Substitute your existing network name. Both containers must be attached to that network. Reserve a stable address for Traefik on it, for example `172.30.80.10`. See [reserving the proxy address](../TURN-SETUP.md#reserve-the-proxy-ip-required-for-both-topologies). Only attach trusted containers to the network.

## 2. Configure Akealens

Check that the project name `akealens`, the storage path and the camera ports are free. Download the [1.1.0 RC1](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1) template in a new directory.

```sh
umask 077
mkdir akealens && cd akealens &&
curl -fsSL https://raw.githubusercontent.com/akea-dev/akealens/v1.1.0-rc.1/compose.traefik.yaml -o compose.yaml
```

| Field | Enter |
| --- | --- |
| `x-lan-ip` | The Docker host's LAN address for ONVIF and WebRTC |
| `ADMIN_PASSWORD` | Replace `CHANGE_ME` with a long, unique password. Follow [the quoting rules](QUICKSTART.md#3-change-two-values). |
| `PUBLIC_URL` | The browser origin, for example `https://camera.example.com` |
| `TRUSTED_PROXY_IP` | The reserved IP of Traefik on the shared network. The default is one trusted hop. |
| `networks.proxy.name` | The exact existing network name if different from `traefik`. Keep `external: true`. |

If your existing network is named `webproxy`, change the last line of the template to `name: webproxy`. Leave the project name at the top and the internal network key `proxy` unchanged.

Check the host storage path (default `/srv/akealens`). See [optional settings](IMAGES.md#optional-settings) for timezone and key handling. The network name enables connectivity. Only the configured proxy IP is trusted to supply forwarded headers.

## 3. Route HTTPS to the service

Use your existing route or load this dynamic configuration through Traefik's file provider. Replace the hostname and entry point as needed. This example uses an existing certificate. If Traefik issues certificates, configure your resolver under `tls`. The template sets `traefik.enable: "false"` to prevent a second, automatic Docker-provider route. The file provider still routes traffic.

```yaml
http:
  routers:
    akealens:
      rule: "Host(`camera.example.com`)"
      entryPoints: [websecure]
      service: akealens
      tls: {}
  services:
    akealens:
      loadBalancer:
        passHostHeader: true
        servers:
          - url: http://akealens:8080
```

Do not publish backend port 8080 on the host. Restrict the router to your LAN. Keep camera callbacks on TCP 8081 and WebRTC on TCP/UDP 8555 private. For remote access follow the [separate HTTPS and TURN guide](../TURN-SETUP.md).

## 4. Start and verify

```sh
docker compose config --quiet && docker compose up -d
docker compose ps
```

1. Once `docker compose ps` shows `healthy`, sign in through your HTTPS hostname as `admin` or your chosen username. Confirm the browser accepts the certificate.
2. Remove both `ADMIN_` entries from the file and run `docker compose config --quiet && docker compose up -d` again. Sign back in to verify the saved account.
3. [Add a camera and check playback](QUICKSTART.md#5-add-your-camera-and-check-the-first-recording). If live video works but motion clips never appear, [check the camera's callback path](INSTALLATION.md#camera-connectivity). Notifications go to the LAN address on TCP 8081, bypassing the HTTPS router.
4. [Back up the stopped data directory](../UPDATE.md#updating-a-published-image) including `installation.key`. Keep your proxy configuration and certificates separately.

If Traefik reports 502, check the shared network and service name. If login fails, confirm the URL and Traefik's actual source IP. Keep forwarded header trust restricted to the proxy.

## Optional integrations

For [Federation](FEDERATION.md), allow the controller to POST to the edge at `/api/federation/v1` over HTTPS. Retain the `Authorization` header and set `TRUSTED_PROXY_IP` to the actual proxy address on the backend network. A LAN-only container with no proxy trust will reject requests even when TLS terminates successfully at Traefik.

For [Home Assistant](HOME-ASSISTANT.md), limit service access to `/api/ha/v1/` and its subpaths. Do not expose the internal go2rtc API.

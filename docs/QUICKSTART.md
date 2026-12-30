# Your first Akealens recording at home

This guide is for a **new 1.0.0 installation** on a trusted LAN. It uses the published image on Linux ARM64 or AMD64. The [1.1.0 interface tour](TOUR.md) shows development features that are absent from this release.

You will download one file, change two values and start Akealens. You can use a phone or computer on your home network to watch the camera.

You need a computer that stays on, such as a Raspberry Pi running 64-bit Linux, with Docker and Docker Compose v2 installed. You also need a [compatible Tapo camera](../COMPATIBILITY.md) on the same network, `curl` and a text editor. No domain name, Traefik or separate settings file is needed.

**Keep this setup inside your trusted home network.** The connection uses unencrypted HTTP. Do not open ports on your router. If you already use Akealens, follow the [update guide](../UPDATE.md) instead. For an existing Traefik setup, use the [HTTPS guide](TRAEFIK.md).

## 1. Find the address of your computer

Open a terminal on the computer that will store your recordings. Run these commands one line at a time.

```sh
docker compose version
hostname -I
```

The first command should show a Compose version. If it fails, [set up Docker and Compose](https://docs.docker.com/compose/install/) before continuing.

Write down the computer's home network address. We will use **192.168.1.50** as an example. If you see several addresses, check the connected devices list on your router for this computer. The camera has its own address, which you will use later.

## 2. Download the setup file

Run these commands in the same terminal. If the folder already exists, stop and check what is in it before continuing.

```sh
umask 077
mkdir akealens && cd akealens &&
curl -fsSL https://raw.githubusercontent.com/akea-dev/akealens/v1.0.0/compose.lan.yaml -o compose.yaml &&
nano compose.yaml
```

Paste the whole block together. If you prefer another text editor, replace `nano` with its name.

## 3. Change two values

Find these two lines near the top of the file. They are in different places. Keep the spaces and quotation marks as they are.

| Find | Change |
| --- | --- |
| `x-lan-ip: &lan-ip "192.168.1.100"` | Replace only `192.168.1.100` with the computer's address from step 1. Keep `&lan-ip`. |
| `ADMIN_PASSWORD: 'CHANGE_ME'` | Replace `CHANGE_ME` with a long, unique password. Save it in your password manager. |

For an easy first setup, use a password manager to generate at least 20 random letters and numbers. If you use a dollar sign, type it twice in the file. Likewise, type a single quote twice inside the single-quoted password.

Leave the other settings alone for now. Recordings and settings will be stored in `/srv/akealens`. Make sure the drive has room for video. Akealens creates its own keys and uses the computer's timezone.

In nano, press **Ctrl+O**, **Enter**, then **Ctrl+X** to save and exit.

## 4. Start Akealens and sign in

```sh
docker compose config --quiet && docker compose up -d
docker compose ps
```

The first start downloads Akealens and may take a few minutes. Once the status shows `healthy`, open a browser on your home network. In the address bar, type `http://`, followed by **the computer's address from step 1**, then `:8080`.

For example, if you entered `192.168.1.50` for `x-lan-ip`, type `http://192.168.1.50:8080`. Use the same address you put in your own file.

Sign in with **admin** and the password you just chose.

After signing in successfully, open `nano compose.yaml` again. Delete the two lines starting with `ADMIN_USERNAME` and `ADMIN_PASSWORD`. Save the file and run `docker compose up -d` again. This removes the initial password from the setup file and container settings. Your account still works.

## 5. Add your camera and check the first recording

1. In the Tapo app, open the camera settings. Enable motion detection and set up a local [Camera Account](https://www.tp-link.com/en/support/faq/2790/) under **Advanced Settings** if you have not already done so. Menu names may vary by model.
2. In Akealens, open **Cameras** and choose **Add camera**. Enter its name and address. Select a saved local account or enter the one you just prepared. You can save it as the default for other cameras. These credentials are separate from your Akealens login.
3. Choose **Save camera**. The Administrator and User roles can see new cameras by default. [Review 1.0.0 permissions](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#camera-permissions-and-default-credentials) before activation. On the camera’s **Overview** tab, select **Test connection and enable recording**.
4. Walk in front of the camera, then leave the area. Wait about a minute so the recording can finish.
5. Open **Live & Archive**, select your camera and play the new event.

When you can play the event, setup is complete. Review available disk space and set how long you want to keep recordings. [Back up the entire `/srv/akealens` folder](../UPDATE.md#updating-a-published-image) while the service is stopped, including `installation.key`. Keep the Compose file with your deployment backup. To record around the clock, see [continuous recording in 1.0.0](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#continuous-recording).

## If something goes wrong

| Problem | First thing to check |
| --- | --- |
| The page will not open | Run `docker compose ps`. Check that the browser is on the same home network and uses the computer's address with port 8080. |
| The container keeps restarting | Run `docker compose logs --tail 30 akealens`. Check that you replaced `CHANGE_ME` and kept the original indentation. Do not post passwords or unedited logs online. |
| Live video works but there is no recording | Check motion detection in the Tapo app. Make sure `x-lan-ip` is the computer's address. Repeat **Test connection** on the camera page. |
| The time looks wrong | Set [the optional timezone](IMAGES.md#optional-settings) and run `docker compose up -d` again. |

[All guides](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Storage](SMB.md) · [Backups](BACKUPS.md) · [Updates](../UPDATE.md)

# Your first Akealens recording at home

[All guides](README.md) · [Check your camera](../COMPATIBILITY.md) · [Already installed?](../UPDATE.md)

**This installs [1.0.0 Stable](https://github.com/akea-dev/akealens/releases/tag/v1.0.0).** Download one file, change two values and play back a short walk past your camera. You can watch from a phone or computer on the same network.

Reading this on `develop`? The [1.1.0 tour](TOUR.md) shows a different interface. [Test that code separately](INSTALLATION.md#try-110-in-isolation) if you want to try the new controls.

**Before you start**

- Connect a compatible Tapo camera to the same network. It must supply H.264 video over RTSP and send ONVIF events. Have the Tapo app ready to configure the local Camera Account and motion detection in step 5.
- Use an always-on computer with 64-bit Linux (ARM64 or AMD64), Docker Engine, Compose v2, `curl` and a text editor. Check that `/srv/akealens` is unused and has space for recordings. The example uses a new Compose project named `akealens`.
- Use a **trusted private network**. HTTP sends credentials and video in clear text. Keep the ports private. For microphone access use [HTTPS](TRAEFIK.md). For access from outside your network, read the [remote access guide](../TURN-SETUP.md).

## 1. Find the address of your computer

Open a terminal on the computer that will store your recordings. Run these commands one line at a time.

```sh
docker compose version
hostname -I
```

The first command should show a Compose version. If it fails, [set up Docker and Compose](https://docs.docker.com/compose/install/) before continuing.

Write down the computer's home network address. We will use **192.168.1.50** as an example. If you see several addresses, check the connected devices list on your router for this computer. Reserve this address in your router if it could change. The camera has its own address, which you will use in step 5.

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

For an easy first setup, generate at least 20 random letters and numbers. If you use a dollar sign, type it twice in the file. Likewise, type a single quote twice inside the single-quoted password.

Leave the other settings alone for now. Recordings and settings will be stored in `/srv/akealens`. Make sure the drive has room for video. Akealens creates its own keys and uses the computer's timezone.

In nano, press **Ctrl+O**, **Enter**, then **Ctrl+X** to save and exit.

## 4. Start Akealens and sign in

```sh
docker compose config --quiet && docker compose up -d
docker compose ps
```

The first start downloads Akealens and may take a few minutes. Run `docker compose ps` again until you see `healthy`. That checks the web service and database. You will test the camera separately.

Open **`http://<computer-address>:8080`** in your browser. For example, if you entered `192.168.1.50` for `x-lan-ip`, open `http://192.168.1.50:8080`.

Sign in with **admin** and the password you just chose.

After signing in successfully, open `nano compose.yaml` again. Delete the two lines starting with `ADMIN_USERNAME` and `ADMIN_PASSWORD`. Save the file, run `docker compose config --quiet && docker compose up -d` again and sign back in if prompted. This removes the initial password from the setup file and container settings. Your account still works.

## 5. Add your camera and check the first recording

1. In the Tapo app, open the camera settings. Enable motion detection and set up a local [Camera Account](https://www.tp-link.com/en/support/faq/2790/) under **Advanced Settings** if you have not already done so. Menu names may vary by model.
2. In Akealens, open **Cameras** and choose **Add camera**. Enter the camera’s name and address. Under **Local camera account (RTSP/ONVIF)**, enter the Camera Account you just prepared or select a saved profile. Only save it as a shared default if other cameras use the same login. Keep the Tapo cloud login and the Akealens admin login separate.
3. Choose **Save camera**. The Administrator and User roles can see new cameras by default. [Review 1.0.0 permissions](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#camera-permissions-and-default-credentials) before activation. On the camera’s **Overview** tab, select **Test connection and enable recording**.
4. Give the recorder time to fill its buffer, then walk past the camera and leave the area quiet for about a minute.
5. Open **Live & Archive**, select your camera and play the event. Look for the approach and the seconds after you left. By default the recorder aims to include 10 seconds before motion and 25 seconds after it stops.

**After the first clip**

- Check storage and retention. The initial 30-day limit can be cut short by low disk space. For round-the-clock recording, see [continuous recording in 1.0.0](https://github.com/akea-dev/akealens/blob/v1.0.0/docs/INSTALLATION.md#continuous-recording).
- [Back up the entire `/srv/akealens` folder](../UPDATE.md#updating-a-published-image) while the service is stopped, including `installation.key`. Keep the Compose file too. A configuration backup alone excludes video.

## If something goes wrong

| Problem | First thing to check |
| --- | --- |
| The page will not open | Run `docker compose ps`. Check that the browser is on the same home network and uses the computer's address with port 8080. |
| The container keeps restarting | Run `docker compose logs --tail 30 akealens`. Check that you replaced `CHANGE_ME` and kept the original indentation. Do not post passwords or unedited logs online. |
| Live video works but there is no recording | Confirm recording is enabled and motion detection is on. The camera must be able to send notifications to the computer at `x-lan-ip` on TCP 8081. Repeat the walk after checking [both directions](INSTALLATION.md#camera-connectivity). |
| The time looks wrong | Set [the optional timezone](IMAGES.md#optional-settings) and run `docker compose up -d` again. |

[All guides](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Storage](SMB.md) · [Backups](BACKUPS.md) · [Updates](../UPDATE.md)

# Party messageboard

A live messageboard for parties: guests scan a QR code on the big screen and
post messages and photos from their phones, which appear on the screen in real
time.

- `/` — dashboard, shows messages live plus a QR code to `/post` (put it on the TV/projector)
- `/post` — phone page: set your name once, then post text and/or a photo
  (photos are shrunk on the phone to ~1600px JPEG, location data stripped)
- Right-click a message on the dashboard to delete it

The app has **no login of its own**. Put it behind a tunnel or reverse proxy
that asks for a password; this guide uses ngrok. By default Caddy only listens
on `127.0.0.1`, so nothing can reach the app except through that tunnel.

## Where to run it

The simplest setup is **the laptop connected to the projector**: run Docker and
ngrok on it and open the dashboard at `http://localhost` in a full-screen
browser. Guests' phones reach it through the ngrok URL in the QR code, over
mobile data or any Wi-Fi, so they don't need to be on the laptop's network.
Keep the laptop plugged in and online, and stop it from going to sleep, for the
whole party.

You can also host it on a server (see [On a server](#on-a-server)) and open the
ngrok URL on whatever drives the projector.

## Prerequisites

- **Docker** with the Compose plugin (`docker compose`, not the old
  `docker-compose`). Docker Desktop includes it on Windows and macOS.
- **ngrok** and a free [ngrok account](https://dashboard.ngrok.com/signup).
  Connect ngrok to your account once with `ngrok config add-authtoken <token>`.
  A fixed ngrok domain (one is free per account) keeps the QR code's URL the
  same between runs.
- **Python 3.10+**, only to turn a backup into images and documents (see
  [Exporting a backup](#exporting-a-backup-to-images-and-documents)).

You don't need ngrok when running on a LAN or when Caddy does HTTPS itself (see
[Without ngrok](#without-ngrok-lan-or-caddy-doing-https-itself)).

## Run

```sh
cp .env.example .env   # set PUBLIC_URL (and optionally AUTH_USER/AUTH_PASSWORD)
docker compose up -d --build
ngrok http 80 --basic-auth "guest:a-long-password"
```

Set `PUBLIC_URL` in `.env` to the ngrok URL so the QR code points to
`<PUBLIC_URL>/post`; with a fixed ngrok domain it never changes. ngrok passwords
must be 8–128 characters.

To show the login on the dashboard card, put the same credentials in `.env` as
`AUTH_USER` / `AUTH_PASSWORD`. Leave them empty and the card shows only the QR code.

After changing `.env`, run `docker compose up -d` again.

### Password in a file: `tp.yml`

Instead of `--basic-auth`, you can keep the login in `tp.yml`, an
[ngrok Traffic Policy](https://ngrok.com/docs/traffic-policy/) file. Copy
[tp.yml.example](tp.yml.example) to `tp.yml` and set the credentials. It runs a
`basic-auth` action on every request before it reaches the app, so this does
the same thing as `--basic-auth`, but the password isn't in your shell history
or command line:

```sh
ngrok http 80 --traffic-policy-file tp.yml
```

```yaml
on_http_request:
  - actions:
      - type: basic-auth
        config:
          credentials:
            - "guest:a-long-password"   # add more "user:password" lines for more logins
```

Use the same user and password for `AUTH_USER` / `AUTH_PASSWORD` in `.env` so the
dashboard card shows the right login. `tp.yml` holds the password in plain text,
so don't share it; it is already listed in `.gitignore`.

## On a server

Any machine that runs Docker works: a home server, a VPS, a cloud VM. Run ngrok
on the same machine as Docker. ngrok makes an outgoing connection, so the server
doesn't need any inbound ports open for the app (keep whatever you use to manage
it, such as SSH).

To have everything come back after a reboot, make sure Docker starts at boot
(on most Linux systems: `sudo systemctl enable docker`) and install ngrok as a
service (`ngrok service install`). The containers restart on their own.

## Without ngrok (LAN, or Caddy doing HTTPS itself)

Set `BIND_ADDRESS=0.0.0.0` to accept connections from the network. **There is
no password then**: anyone who can reach the host can post, delete and
download the dump. For a public domain with automatic HTTPS, also set
`SITE_ADDRESS=board.example.com` and open ports 80/443.

On a LAN with `SITE_ADDRESS=:80` and no `PUBLIC_URL`, the QR uses whatever
address the dashboard was opened at, so open it via the host's IP, not `localhost`.

> **Warning:** on a LAN, guests' phones must be **connected to the same Wi-Fi
> network** as the host. Phones on mobile data, or on a guest Wi-Fi isolated
> from the host's network, can't reach the app, so the QR code won't open for them.

If a proxy in front blocks live streaming (SSE), the dashboard notices and
falls back to refreshing every 3 s.

## Easter eggs

[eggs/eggs.json](eggs/eggs.json) lists things that fly across the dashboard when
a new message contains a keyword (in the message text, not the sender's name).
Edit it while running: dashboards pick up changes within ~5 s (no rebuild,
restart or reload). Each entry:

| Field       | Meaning                                                         | Default  |
|-------------|-----------------------------------------------------------------|----------|
| `match`     | Word or list of words; triggers if any appears in the message (any case, also inside longer words) | — |
| `content`   | Emoji/text that flies                                           | —        |
| `image`     | Instead of `content`: a file in `eggs/`, e.g. `"sleigh.png"`    | —        |
| `trail`     | Smaller emoji/text trailing behind                              | none     |
| `caption`   | Gold text floating above                                        | none     |
| `direction` | `"left"` (enters right, exits left) or `"right"`                | `"left"` |
| `seconds`   | Time to cross the screen                                        | `8`      |
| `size`      | Height in rem                                                   | `6`      |

Example entry:

```json
{ "match": ["auguri", "buon natale"], "content": "🎁🎄🎁", "caption": "Auguri!", "direction": "right", "seconds": 6 }
```

The file must stay valid JSON (commas between entries, double quotes). If it
breaks, dashboards keep using the last good version and log a warning in the
browser console.

## Backup

Download everything (messages + photos) as gzipped SQL from `/api/dump`. To
restore into a running stack:

```sh
gunzip -c messageboard-YYYYMMDD-HHMM.sql.gz | docker compose exec -T db psql -U board board
```

To wipe all messages and photos, stop the stack and delete its data volumes with
`docker compose down -v`.

### Exporting a backup to images and documents

`export_dump.py` turns a dump into files you can print or share. Set it up once
(Python 3.10+):

```sh
python -m venv .venv
.venv/Scripts/pip install -r requirements-export.txt   # .venv/bin/pip on Linux/macOS
```

Create a `messageboard_dump/` folder next to the script, put the dump (`.sql` or
`.sql.gz`) in it and run:

```sh
.venv/Scripts/python export_dump.py --preview   # only the first photo, to check the style
.venv/Scripts/python export_dump.py             # everything
```

By default it reads the newest dump in `messageboard_dump/`. You can also pass a
dump path, and choose the output folder with `-o` (default `output/`). It writes:

- `images/NNN_name.png`: every photo, with the name and message underneath
- `messages.docx`: the text-only messages
- `messageboard.pdf`: all messages as cards in two columns on A4 pages

Colours, fonts and sizes are set in the `STYLE` section at the top of the
script. The default fonts are Windows ones (Georgia, Segoe UI): on other systems,
change `NAME_FONT` and `BODY_FONT` to `.ttf` files you have. Emoji are drawn
with Twemoji pictures, downloaded on the first run into `.emoji_cache/`, so that
run needs internet access.


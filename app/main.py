import asyncio
import io
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import asyncpg
import segno
from fastapi import FastAPI, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

DATABASE_URL = os.environ["DATABASE_URL"]
SITE_ADDRESS = os.environ.get("SITE_ADDRESS", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "")
STATIC = Path(__file__).parent / "static"
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # phones shrink photos to ~300 KB before upload
# Columns for listing: never pull image bytes, just whether there is one.
COLUMNS = "id, name, body, created_at, image IS NOT NULL AS has_image"

# One queue per connected dashboard. Single process, so in-memory fan-out is enough.
subscribers: set[asyncio.Queue] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await asyncpg.create_pool(DATABASE_URL)
    await app.state.pool.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    await app.state.pool.execute(
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS image BYTEA"
    )
    yield
    await app.state.pool.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
# Easter eggs: eggs.json plus any images it uses. Mounted from ./eggs by compose,
# so edits apply without a rebuild.
app.mount("/eggs", StaticFiles(directory=os.environ.get("EGGS_DIR", "/srv/eggs")), name="eggs")


def row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "body": row["body"],
        "created_at": row["created_at"].isoformat(),
        "image": f"/api/images/{row['id']}" if row["has_image"] else None,
    }


@app.get("/")
async def dashboard():
    return FileResponse(STATIC / "dashboard.html")


@app.get("/post")
async def post_page():
    return FileResponse(STATIC / "post.html")


def post_url(request: Request) -> str:
    """Public URL of /post, derived from PUBLIC_URL, SITE_ADDRESS or the request."""
    if PUBLIC_URL:
        return PUBLIC_URL.rstrip("/") + "/post"
    # Caddy allows a comma/space separated list of addresses; take the first.
    site = SITE_ADDRESS.replace(",", " ").split()[0] if SITE_ADDRESS.strip() else ""
    if site and not site.startswith(":"):
        if "://" not in site:
            site = "https://" + site  # a named host gets automatic HTTPS from Caddy
        return site.rstrip("/") + "/post"
    # Catch-all address like ":80": use whatever host the browser used.
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("host", request.url.netloc)
    return f"{proto}://{host}/post"


@app.get("/api/join")
async def join_info(request: Request):
    """What the dashboard shows next to the QR code."""
    return {
        "url": post_url(request),
        "user": os.environ.get("AUTH_USER", ""),
        "password": os.environ.get("AUTH_PASSWORD", ""),
    }


@app.get("/qr.svg")
async def qr(request: Request):
    buf = io.BytesIO()
    segno.make(post_url(request), error="m").save(
        buf, kind="svg", scale=10, border=2, dark="#111", light="#fff"
    )
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


def broadcast(event: str, data: dict) -> None:
    for q in list(subscribers):
        q.put_nowait((event, data))


@app.get("/api/messages")
async def list_messages(request: Request, limit: int = Query(200, ge=1, le=200)):
    rows = await request.app.state.pool.fetch(
        f"SELECT {COLUMNS} FROM messages ORDER BY id DESC LIMIT $1", limit
    )
    return [row_to_dict(r) for r in rows]


@app.post("/api/messages", status_code=201)
async def create_message(
    request: Request,
    name: str = Form(max_length=40),
    body: str = Form("", max_length=500),
    image: UploadFile | None = None,
):
    name, body = name.strip(), body.strip()
    img = None
    if image is not None:
        img = await image.read(MAX_IMAGE_BYTES + 1)
        if len(img) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Image too large")
        if not img.startswith(b"\xff\xd8\xff"):  # the post page always sends JPEG
            raise HTTPException(415, "Image must be a JPEG")
    if not name or not (body or img):
        raise HTTPException(422, "Name and a message or photo are required")
    row = await request.app.state.pool.fetchrow(
        f"INSERT INTO messages (name, body, image) VALUES ($1, $2, $3) RETURNING {COLUMNS}",
        name, body, img,
    )
    data = row_to_dict(row)
    broadcast("message", data)
    return data


@app.get("/api/images/{msg_id}")
async def get_image(msg_id: int, request: Request):
    data = await request.app.state.pool.fetchval(
        "SELECT image FROM messages WHERE id = $1", msg_id
    )
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="image/jpeg", headers={
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    })


@app.delete("/api/messages/{msg_id}", status_code=204)
async def delete_message(msg_id: int, request: Request):
    await request.app.state.pool.execute("DELETE FROM messages WHERE id = $1", msg_id)
    broadcast("delete", {"id": msg_id})


@app.get("/api/dump")
async def dump():
    """Download the whole database (messages + photos) as gzipped SQL.

    Restore with: gunzip -c file.sql.gz | docker compose exec -T db psql -U board board
    """
    proc = await asyncio.create_subprocess_exec(
        "pg_dump", "--no-owner", "--clean", "--if-exists", "--compress=6", DATABASE_URL,
        stdout=asyncio.subprocess.PIPE,
    )

    async def chunks():
        try:
            while chunk := await proc.stdout.read(64 * 1024):
                yield chunk
        finally:
            if proc.returncode is None:
                proc.kill()  # client went away mid-download
            await proc.wait()

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return StreamingResponse(chunks(), media_type="application/gzip", headers={
        "Content-Disposition": f'attachment; filename="messageboard-{stamp}.sql.gz"',
    })


@app.get("/api/stream")
async def stream():
    q: asyncio.Queue = asyncio.Queue()
    subscribers.add(q)

    async def events():
        # Lets the dashboard confirm streaming works (some proxies/tunnels block it).
        yield "event: hello\ndata: {}\n\n"
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"  # keepalive
        finally:
            subscribers.discard(q)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )

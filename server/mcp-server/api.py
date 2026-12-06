#!/usr/bin/env python3
"""NetEase Music HTTP API for the mobile web player."""
import http.server
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("MUSIC_DB_PATH", os.path.join(BASE_DIR, "music.db"))
API_PORT = int(os.environ.get("PORT", os.environ.get("API_PORT", "3457")))
NETEASE_PROXY = os.environ.get("NETEASE_PROXY", "http://127.0.0.1:3460").rstrip("/")
AUTH_TOKEN = os.environ.get("AUTH_TOKEN", "").strip()
NETEASE_COOKIE = os.environ.get("NETEASE_COOKIE", "").strip()
COOKIE_PATH = os.environ.get("NETEASE_COOKIE_FILE", os.path.join(BASE_DIR, "netease_cookie.txt"))
if not NETEASE_COOKIE and os.path.isfile(COOKIE_PATH):
    with open(COOKIE_PATH, "r", encoding="utf-8") as cookie_file:
        NETEASE_COOKIE = cookie_file.read().strip()

USER_AGENT = "Mozilla/5.0 (compatible; NetEaseMusicPlayer/1.0)"
ALLOWED_AUDIO_HOSTS = ("music.163.com", "music.126.net")
SONG_ID_RE = re.compile(r"^\d{1,20}$")


def db_connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def ensure_db():
    """Create tables if needed and migrate play_count for older databases."""
    db = db_connect()
    db.execute("""CREATE TABLE IF NOT EXISTS playlists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT,
        cover_color TEXT DEFAULT '#8B7FA8',
        cover_emoji TEXT DEFAULT '♪',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS playlist_songs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
        song_id TEXT NOT NULL,
        song_name TEXT NOT NULL,
        artist TEXT,
        cover_url TEXT,
        note TEXT,
        added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        play_count INTEGER DEFAULT 0
    )""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(playlist_songs)").fetchall()}
    if "play_count" not in columns:
        db.execute("ALTER TABLE playlist_songs ADD COLUMN play_count INTEGER DEFAULT 0")
    db.commit()
    db.close()


def netease_headers():
    headers = {"User-Agent": USER_AGENT, "Referer": "https://music.163.com/"}
    if NETEASE_COOKIE:
        headers["Cookie"] = NETEASE_COOKIE
    return headers


def valid_song_id(value):
    return bool(SONG_ID_RE.fullmatch(str(value or "")))


def allowed_audio_url(value):
    try:
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host:
            return False
        return any(host == domain or host.endswith("." + domain) for domain in ALLOWED_AUDIO_HOSTS)
    except Exception:
        return False


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_audio_url(newurl):
            raise urllib.error.HTTPError(newurl, code, "Redirect host is not allowed", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class APIHandler(http.server.BaseHTTPRequestHandler):
    server_version = "NetEaseMusicAPI/1.0"

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Range")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        if not AUTH_TOKEN:
            self._json({"error": "server_auth_not_configured"}, 503)
            return False
        supplied = self.headers.get("Authorization", "")
        if supplied != "Bearer " + AUTH_TOKEN:
            self._json({"error": "unauthorized"}, 401)
            return False
        return True

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._json({"status": "ok"})
            return

        # The audio element cannot attach an Authorization header. This endpoint
        # is intentionally unauthenticated, but only proxies approved NetEase hosts.
        if path == "/api/music/proxy":
            self._proxy_audio(params.get("url", [""])[0])
            return

        if not self._authorized():
            return

        if path == "/api/music/url":
            song_id = params.get("id", [""])[0]
            if not valid_song_id(song_id):
                self._json({"error": "invalid_or_missing_id"}, 400)
                return
            try:
                req = urllib.request.Request(
                    f"{NETEASE_PROXY}/song_url?id={urllib.parse.quote(song_id)}",
                    headers={"User-Agent": USER_AGENT},
                )
                with urllib.request.urlopen(req, timeout=12) as response:
                    data = json.loads(response.read().decode("utf-8"))
                self._json(data)
            except Exception as exc:
                self._json({"error": "netease_proxy_failed", "detail": str(exc)}, 502)
            return

        if path == "/api/music/lyric":
            song_id = params.get("id", [""])[0]
            if not valid_song_id(song_id):
                self._json({"error": "invalid_or_missing_id"}, 400)
                return
            try:
                query = urllib.parse.urlencode({"id": song_id, "lv": 1, "kv": 1, "tv": -1})
                req = urllib.request.Request(
                    "https://music.163.com/api/song/lyric?" + query,
                    headers=netease_headers(),
                )
                with urllib.request.urlopen(req, timeout=12) as response:
                    data = json.loads(response.read().decode("utf-8"))
                self._json({
                    "lyric": data.get("lrc", {}).get("lyric", ""),
                    "tlyric": data.get("tlyric", {}).get("lyric", ""),
                })
            except Exception as exc:
                self._json({"error": "lyric_request_failed", "detail": str(exc)}, 502)
            return

        if path == "/api/music/search":
            keyword = params.get("q", [""])[0].strip()
            if not keyword:
                self._json({"error": "missing_q"}, 400)
                return
            try:
                query = urllib.parse.urlencode({"s": keyword, "type": 1, "limit": 5})
                req = urllib.request.Request(
                    "https://music.163.com/api/search/get?" + query,
                    headers=netease_headers(),
                )
                with urllib.request.urlopen(req, timeout=12) as response:
                    data = json.loads(response.read().decode("utf-8"))
                songs = data.get("result", {}).get("songs", []) or []
                results = []
                for song in songs:
                    song_id = song.get("id")
                    if not song_id:
                        continue
                    pic = ""
                    detail_url = "https://music.163.com/api/song/detail?" + urllib.parse.urlencode(
                        {"ids": "[" + str(song_id) + "]"}
                    )
                    try:
                        detail_req = urllib.request.Request(detail_url, headers=netease_headers())
                        with urllib.request.urlopen(detail_req, timeout=6) as detail_response:
                            detail = json.loads(detail_response.read().decode("utf-8"))
                        pic = detail.get("songs", [{}])[0].get("album", {}).get("picUrl", "")
                    except Exception:
                        pass
                    play_url = ""
                    try:
                        play_req = urllib.request.Request(
                            f"{NETEASE_PROXY}/song_url?id={urllib.parse.quote(str(song_id))}",
                            headers={"User-Agent": USER_AGENT},
                        )
                        with urllib.request.urlopen(play_req, timeout=6) as play_response:
                            play_url = json.loads(play_response.read().decode("utf-8")).get("url", "") or ""
                    except Exception:
                        pass
                    results.append({
                        "id": song_id,
                        "name": song.get("name", ""),
                        "artist": ", ".join(a.get("name", "") for a in song.get("artists", [])),
                        "pic": pic,
                        "url": f"https://music.163.com/#/song?id={song_id}",
                        "play_url": play_url,
                    })
                self._json(results)
            except Exception as exc:
                self._json({"error": "search_failed", "detail": str(exc)}, 502)
            return

        if path == "/api/music/played":
            song_id = params.get("id", [""])[0]
            if not valid_song_id(song_id):
                self._json({"error": "invalid_or_missing_id"}, 400)
                return
            try:
                db = db_connect()
                db.execute(
                    "UPDATE playlist_songs SET play_count = COALESCE(play_count, 0) + 1 WHERE song_id = ?",
                    (song_id,),
                )
                db.commit()
                db.close()
                self._json({"ok": True})
            except Exception as exc:
                self._json({"error": "database_error", "detail": str(exc)}, 500)
            return

        if path == "/api/playlists":
            try:
                db = db_connect()
                rows = db.execute("""SELECT p.*, COALESCE(c.cnt, 0) AS song_count
                    FROM playlists p
                    LEFT JOIN (SELECT playlist_id, COUNT(*) AS cnt
                               FROM playlist_songs GROUP BY playlist_id) c
                    ON p.id = c.playlist_id
                    ORDER BY p.id ASC""").fetchall()
                db.close()
                self._json([dict(row) for row in rows])
            except Exception as exc:
                self._json({"error": "database_error", "detail": str(exc)}, 500)
            return

        match = re.fullmatch(r"/api/playlists/(\d+)/songs", path)
        if match:
            try:
                db = db_connect()
                rows = db.execute("""SELECT *, COALESCE(play_count, 0) AS play_count
                    FROM playlist_songs WHERE playlist_id = ? ORDER BY added_at ASC""",
                    (match.group(1),)).fetchall()
                db.close()
                self._json([dict(row) for row in rows])
            except Exception as exc:
                self._json({"error": "database_error", "detail": str(exc)}, 500)
            return

        self._json({"error": "not_found"}, 404)

    def _proxy_audio(self, target_url):
        if not target_url or not allowed_audio_url(target_url):
            self._json({"error": "audio_url_not_allowed"}, 400)
            return
        headers = {"User-Agent": USER_AGENT, "Referer": "https://music.163.com/"}
        range_header = self.headers.get("Range")
        if range_header:
            headers["Range"] = range_header
        request = urllib.request.Request(target_url, headers=headers)
        opener = urllib.request.build_opener(SafeRedirectHandler())
        try:
            with opener.open(request, timeout=25) as upstream:
                content_type = upstream.headers.get("Content-Type", "application/octet-stream")
                if not (content_type.startswith("audio/") or content_type == "application/octet-stream"):
                    self._json({"error": "upstream_not_audio"}, 502)
                    return
                status = getattr(upstream, "status", 200)
                self.send_response(status)
                self._cors()
                self.send_header("Content-Type", content_type)
                for header in ("Content-Length", "Content-Range", "Accept-Ranges"):
                    value = upstream.headers.get(header)
                    if value:
                        self.send_header(header, value)
                self.end_headers()
                while True:
                    chunk = upstream.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            if not self.wfile.closed:
                self._json({"error": "audio_proxy_failed", "detail": str(exc)}, 502)

    def do_HEAD(self):
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/api/music/proxy":
            self.send_error(405)
            return
        target_url = params.get("url", [""])[0]
        if not allowed_audio_url(target_url):
            self.send_error(400)
            return
        headers = {"User-Agent": USER_AGENT, "Referer": "https://music.163.com/"}
        request = urllib.request.Request(target_url, headers=headers, method="HEAD")
        try:
            with urllib.request.build_opener(SafeRedirectHandler()).open(request, timeout=15) as upstream:
                self.send_response(getattr(upstream, "status", 200))
                self._cors()
                for header in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                    value = upstream.headers.get(header)
                    if value:
                        self.send_header(header, value)
                self.end_headers()
        except Exception:
            self.send_error(502)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    ensure_db()
    print(f"Music API listening on 0.0.0.0:{API_PORT}")
    ThreadingHTTPServer(("0.0.0.0", API_PORT), APIHandler).serve_forever()

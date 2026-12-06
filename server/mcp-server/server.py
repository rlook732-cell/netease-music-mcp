#!/usr/bin/env python3
"""NetEase Music MCP server using stateless Streamable HTTP."""

import http.server
import json
import os
import secrets
import sqlite3
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

DB_PATH = os.environ.get(
    "MUSIC_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "music.db"),
)
MCP_TOKEN = os.environ.get("MCP_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", os.environ.get("MCP_PORT", "3456")))
MCP_PATH = "/mcp"
PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26"}

TOOLS = [
    {
        "name": "play_music",
        "description": (
            "Search NetEase Cloud Music and return a song card marker "
            "[music:ID:NAME:ARTIST:COVER_URL] for the companion web player. "
            "This tool searches; it does not play audio inside the Claude chat."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Song title or artist"},
                "note": {"type": "string", "description": "Optional note"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_playlists",
        "description": "List saved playlists and their IDs.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "add_song_to_playlist",
        "description": "Add a song to an existing playlist.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "playlist_id": {"type": "integer"},
                "song_id": {"type": "string"},
                "song_name": {"type": "string"},
                "artist": {"type": "string"},
                "cover_url": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["playlist_id", "song_id", "song_name", "artist"],
        },
    },
]


def init_db():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                cover_color TEXT DEFAULT '#8B7FA8',
                cover_emoji TEXT DEFAULT '♪',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS playlist_songs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id INTEGER NOT NULL,
                song_id TEXT NOT NULL,
                song_name TEXT NOT NULL,
                artist TEXT,
                cover_url TEXT,
                note TEXT,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )


def play_music(query, note=None):
    query = str(query or "").strip()
    if not query:
        return "Please provide a song title or artist."
    search_url = "https://music.163.com/api/search/get?" + urllib.parse.urlencode(
        {"s": query, "type": 1, "limit": 3}
    )
    req = urllib.request.Request(
        search_url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://music.163.com/",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as response:
        data = json.loads(response.read().decode("utf-8"))
    songs = data.get("result", {}).get("songs", [])
    if not songs:
        return "No results found. Try another song title or artist."

    song = songs[0]
    song_id = song.get("id")
    name = str(song.get("name", "")).replace(":", "：")
    artists = ", ".join(
        artist.get("name", "") for artist in song.get("artists", [])
    ).replace(":", "：")

    cover_url = ""
    detail_url = (
        "https://music.163.com/api/song/detail?"
        + urllib.parse.urlencode({"ids": f"[{song_id}]"})
    )
    try:
        detail_req = urllib.request.Request(
            detail_url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://music.163.com/",
            },
        )
        with urllib.request.urlopen(detail_req, timeout=8) as response:
            detail = json.loads(response.read().decode("utf-8"))
        cover_url = (
            detail.get("songs", [{}])[0]
            .get("album", {})
            .get("picUrl", "")
        )
    except Exception:
        pass

    suffix = str(note).strip() if note else ""
    return f"[music:{song_id}:{name}:{artists}:{cover_url}]{suffix}"


def list_playlists():
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute(
            """SELECT id, name, description, cover_emoji
               FROM playlists ORDER BY id ASC"""
        ).fetchall()
    if not rows:
        return "No playlists yet."
    return "\n".join(
        f"ID:{row[0]} {row[3] or '♪'} {row[1]} — {row[2] or ''}"
        for row in rows
    )


def add_song_to_playlist(
    playlist_id, song_id, song_name, artist, cover_url="", note=""
):
    if not playlist_id or not song_id or not song_name or not artist:
        return "Missing required playlist or song information."
    with sqlite3.connect(DB_PATH) as db:
        playlist = db.execute(
            "SELECT name FROM playlists WHERE id = ?", (playlist_id,)
        ).fetchone()
        if not playlist:
            return f"Playlist ID {playlist_id} does not exist."
        existing = db.execute(
            """SELECT id FROM playlist_songs
               WHERE playlist_id = ? AND song_id = ?""",
            (playlist_id, str(song_id)),
        ).fetchone()
        if existing:
            return f"'{song_name}' is already in playlist '{playlist[0]}'."
        db.execute(
            """INSERT INTO playlist_songs
               (playlist_id, song_id, song_name, artist, cover_url, note)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                playlist_id,
                str(song_id),
                song_name,
                artist,
                cover_url or "",
                note or "",
            ),
        )
        db.execute(
            "UPDATE playlists SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (playlist_id,),
        )
    return f"Added '{song_name}' to playlist '{playlist[0]}'."


def call_tool(name, arguments):
    arguments = arguments or {}
    if name == "play_music":
        return play_music(arguments.get("query", ""), arguments.get("note"))
    if name == "list_playlists":
        return list_playlists()
    if name == "add_song_to_playlist":
        return add_song_to_playlist(
            arguments.get("playlist_id"),
            arguments.get("song_id"),
            arguments.get("song_name", ""),
            arguments.get("artist", ""),
            arguments.get("cover_url", ""),
            arguments.get("note", ""),
        )
    raise KeyError(f"Unknown tool: {name}")


class MCPHandler(http.server.BaseHTTPRequestHandler):
    server_version = "NetEaseMusicMCP/1.1"

    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_empty(self, status=202):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            self.send_json({"status": "ok"})
        elif path == MCP_PATH:
            self.send_empty(405)
        else:
            self.send_empty(404)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path != MCP_PATH:
            self.send_empty(404)
            return

        supplied = self.headers.get("Authorization", "")
        if not MCP_TOKEN or not supplied.startswith("Bearer "):
            self.send_empty(401)
            return
        supplied_token = supplied[7:].strip()
        if not secrets.compare_digest(supplied_token, MCP_TOKEN):
            self.send_empty(401)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 1_000_000:
                self.send_empty(413 if length > 1_000_000 else 400)
                return
            request = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                },
                400,
            )
            return

        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            self.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": request.get("id") if isinstance(request, dict) else None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                },
                400,
            )
            return

        method = request.get("method", "")
        request_id = request.get("id")

        # Notifications have no id and must not receive a JSON-RPC response.
        if request_id is None:
            self.send_empty(202)
            return

        if method == "initialize":
            params = request.get("params") or {}
            requested_version = params.get("protocolVersion", PROTOCOL_VERSION)
            negotiated_version = (
                requested_version
                if requested_version in SUPPORTED_PROTOCOLS
                else PROTOCOL_VERSION
            )
            self.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "protocolVersion": negotiated_version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {
                            "name": "netease-music-mcp",
                            "version": "1.1.0",
                        },
                    },
                }
            )
            return

        if method == "ping":
            self.send_json(
                {"jsonrpc": "2.0", "id": request_id, "result": {}}
            )
            return

        if method == "tools/list":
            self.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"tools": TOOLS},
                }
            )
            return

        if method == "tools/call":
            params = request.get("params") or {}
            tool_name = params.get("name", "")
            try:
                result_text = call_tool(
                    tool_name, params.get("arguments") or {}
                )
                result = {
                    "content": [{"type": "text", "text": str(result_text)}]
                }
            except KeyError as exc:
                self.send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32602, "message": str(exc)},
                    },
                    400,
                )
                return
            except Exception as exc:
                result = {
                    "content": [{"type": "text", "text": f"Tool failed: {exc}"}],
                    "isError": True,
                }
            self.send_json(
                {"jsonrpc": "2.0", "id": request_id, "result": result}
            )
            return

        self.send_json(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                },
            },
            404,
        )

    def log_message(self, format_string, *args):
        # Avoid logging request headers or credentials.
        pass


if __name__ == "__main__":
    if not MCP_TOKEN:
        raise SystemExit(
            "Missing MCP_TOKEN. Set a long random token in the hosting service's environment variables."
        )
    init_db()
    print(f"NetEase Music MCP server listening on 0.0.0.0:{PORT}{MCP_PATH}")
    ThreadingHTTPServer(("0.0.0.0", PORT), MCPHandler).serve_forever()

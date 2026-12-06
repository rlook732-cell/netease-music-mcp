
'use strict';

const http = require('http');
const { URL } = require('url');
const { song_url_v1, song_url, search } = require('NeteaseCloudMusicApi');

const PORT = Number(process.env.PORT || process.env.NETEASE_PORT || 3460);
const HOST = '0.0.0.0';
const COOKIE = process.env.NETEASE_COOKIE || '';

function send(res, status, body) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, Authorization',
  });
  res.end(JSON.stringify(body));
}

const server = http.createServer(async (req, res) => {
  if (req.method === 'OPTIONS') return send(res, 204, {});
  if (req.method !== 'GET') return send(res, 405, { error: 'Method not allowed' });

  let parsed;
  try {
    parsed = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  } catch {
    return send(res, 400, { error: 'Invalid URL' });
  }

  try {
    if (parsed.pathname === '/health' || parsed.pathname === '/') {
      return send(res, 200, { ok: true, service: 'netease-proxy' });
    }

    if (parsed.pathname === '/song_url') {
      const id = Number.parseInt(parsed.searchParams.get('id'), 10);
      if (!Number.isSafeInteger(id) || id <= 0) {
        return send(res, 400, { error: 'A valid song id is required' });
      }
      // Try the newer endpoint first, then fall back to the legacy endpoint.
      let result = await song_url_v1({ id, level: 'standard', cookie: COOKIE });
      let data = result?.body?.data?.[0] || result?.data?.[0] || null;
      let songUrl = data?.url || null;
      let code = data?.code ?? result?.body?.code ?? result?.code ?? null;

      if (!songUrl) {
        result = await song_url({ id, cookie: COOKIE });
        data = result?.body?.data?.[0] || result?.data?.[0] || null;
        songUrl = data?.url || null;
        code = data?.code ?? result?.body?.code ?? result?.code ?? code;
      }

      if (songUrl) songUrl = songUrl.replace(/^http:\/\//i, 'https://');
      return send(res, 200, { url: songUrl, code });
    }

    if (parsed.pathname === '/search') {
      const q = (parsed.searchParams.get('q') || '').trim();
      if (!q) return send(res, 400, { error: 'Search keyword is required' });
      const result = await search({ keywords: q, limit: 5, cookie: COOKIE });
      return send(res, 200, { songs: result?.body?.result?.songs || [] });
    }

    return send(res, 404, { error: 'Not found' });
  } catch (error) {
    console.error(error);
    return send(res, 502, { error: 'NetEase upstream request failed' });
  }
});

server.listen(PORT, HOST, () => {
  console.log(`netease-proxy listening on ${HOST}:${PORT}`);
});

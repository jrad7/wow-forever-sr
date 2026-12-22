"""Web server for the soft-reserve helper:  python3 -m srsite.server   (PORT and HOST come from the environment)

The guild and the raid settings everyone starts from are in guild.json. Nothing a visitor enters is stored.
"""
import collections
import json
import math
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import srplan as P
from . import webdata as W
from .webdata import WebError

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
FILES = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css')}
GUILD_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'guild.json')
MAX_BODY = 64 << 10
MIN_LEVEL = 60      # lower-level guild members aren't listed
PER_MIN = 40        # plans per visitor per minute
HEADERS = {
    'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Robots-Tag': 'noindex',
}


class Limiter:
    """Best effort: the visitor address comes from a proxy header a client could fake. webdata.FETCHES_PER_MIN is the hard cap."""

    def __init__(self, per_min):
        self.per_min, self.hits, self.lock = per_min, {}, threading.Lock()

    def ok(self, who, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            if len(self.hits) > 2000:
                self.hits = {k: q for k, q in self.hits.items() if q and now - q[-1] < 60}
            q = self.hits.setdefault(who, collections.deque())
            while q and now - q[0] >= 60:
                q.popleft()
            if len(q) >= self.per_min:
                return False
            q.append(now)
            return True


class BadRequest(ValueError):
    pass


def _number(v, lo, hi, what):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise BadRequest(f'{what} should be a number') from None
    if not math.isfinite(v):
        raise BadRequest(f'{what} should be a number')
    return min(max(v, lo), hi)


def _text(body, key, limit):
    v = body.get(key) or ''
    if not isinstance(v, str) or len(v) > limit:
        raise BadRequest(f'{key} is too long or not text')
    return v.strip()


def plan_args(body):
    """Validated (armory reference, keyword arguments for srplan.plan) from a request body."""
    if not isinstance(body, dict):
        raise BadRequest('Expected a JSON object')
    who = _text(body, 'armory', 300)
    if not who:
        raise BadRequest("Enter a character's armory link, or their first and last name.")
    raid = _text(body, 'raid', 20) or 'barrow'
    if raid not in P.RAIDS:
        raise BadRequest('Unknown raid')
    kills = body.get('kills') or {}
    if not isinstance(kills, dict) or len(kills) > 50:
        raise BadRequest('kills should map boss names to percentages')
    return who, {
        'raid': raid, 'spec': _text(body, 'spec', 40) or None, 'build': _text(body, 'build', 60) or None,
        'kills': {b: _number(p, 0, 100, 'Kill chance') / 100 for b, p in kills.items()},
        'srs': int(_number(body.get('srs', 2), 1, 5, 'Reserves each')), 'allow_dup': bool(body.get('allow_dup')),
        'open_rollers': _number(body.get('open_rollers', 3), 0, 39, 'Others rolling'), 'sr_text': _text(body, 'sr_text', 60000)}


def load_guild(path=GUILD_FILE):
    """guild.json, with the raid settings checked the same way as a visitor's."""
    with open(path, encoding='utf-8') as f:
        d = json.load(f)
    r = d.get('raid')
    if r:
        _, a = plan_args({**r, 'armory': d['guild']})
        unknown = set(a['kills']) - set(P.RAIDS[a['raid']]['bosses'])
        if unknown:
            raise BadRequest(f"guild.json has bosses that aren't in {a['raid']}: {', '.join(sorted(unknown))}")
        d['raid'] = {'raid': a['raid'], 'kills': {b: round(p * 100) for b, p in a['kills'].items()}, 'srs': a['srs'],
                     'allow_dup': a['allow_dup'], 'open_rollers': a['open_rollers'], 'sr_text': a['sr_text'],
                     'updated': int(r.get('updated') or 0)}
    return d


def members(guild):
    """The live roster, or the copy saved with the last publish if the armory doesn't answer."""
    global _roster_retry
    if time.monotonic() >= _roster_retry:
        try:
            return W.guild_roster(guild['guild'], guild.get('region', 'us'))
        except WebError as e:
            print(f'WARNING: guild roster lookup failed, using the saved copy: {e}', flush=True)
            _roster_retry = time.monotonic() + 300
    return guild.get('members') or []


_roster_retry = 0.0
limiter = Limiter(PER_MIN)


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = 'srsite', ''
    timeout = 30

    def log_message(self, *a):      # no visitor addresses or names in the logs
        pass

    def _send(self, code, body, ctype='application/json', cache='no-store'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for k, v in {**HEADERS, 'Content-Type': ctype + '; charset=utf-8', 'Content-Length': str(len(data)), 'Cache-Control': cache}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def _visitor(self):
        return (self.headers.get('X-Forwarded-For') or self.client_address[0]).split(',')[0].strip()[:60]

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/healthz':
            return self._send(200, {'ok': True})
        if path == '/api/meta':
            g = self.server.guild
            return self._send(200, {'guild': g['guild'], 'members': [m for m in members(g) if m['level'] >= MIN_LEVEL], 'settings': g.get('raid'),
                                    'specs': P.spec_list(), 'raids': P.raid_list()})
        if path in FILES:
            name, ctype = FILES[path]
            with open(os.path.join(STATIC, name), 'rb') as f:
                return self._send(200, f.read(), ctype, 'no-cache')
        self._send(404, {'error': 'Not found'})

    do_HEAD = do_GET

    def do_POST(self):
        self.close_connection = True
        if urlsplit(self.path).path != '/api/plan':
            return self._send(404, {'error': 'Not found'})
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= MAX_BODY:
            return self._send(413, {'error': 'That SR list is too long.'})
        raw = self.rfile.read(n)
        if not limiter.ok(self._visitor()):
            return self._send(429, {'error': 'Too many requests. Wait a minute and try again.'})
        try:
            try:
                body = json.loads(raw or b'{}')
            except ValueError:
                raise BadRequest('Expected JSON') from None
            who, args = plan_args(body)
            self._send(200, P.plan(P.armory_character(who), **args))
        except (BadRequest, WebError) as e:
            self._send(400, {'error': str(e)})
        except ValueError as e:
            traceback.print_exc()
            self._send(400, {'error': str(e) if 'SR list' in str(e) else "Couldn't work that out. Check the character and SR list."})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self._send(500, {'error': 'Something went wrong on the server. Try again in a minute.'})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    guild = {'guild': '', 'members': []}


def warm():
    """Fetch the raid loot tables up front, so the first visitor after a restart waits less."""
    try:
        print(f'loot tables ready: {len(P.loot_table())} drops', flush=True)
    except Exception as e:
        print(f'WARNING: Wowhead lookup failed at startup: {e}', flush=True)


def main():
    host, port = os.environ.get('HOST', '0.0.0.0'), int(os.environ.get('PORT') or 10000)
    srv = Server((host, port), Handler)
    srv.guild = load_guild()
    print(f'listening on {host}:{port}', flush=True)
    threading.Thread(target=warm, daemon=True).start()
    threading.Thread(target=members, args=(srv.guild,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()

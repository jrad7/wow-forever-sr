"""Web lookups for the soft-reserve tool: Wowhead guides/tooltips, the Blizzard armory and softres.it.

Only fixed hosts are contacted; pasted links are reduced to an ID/name and the URL is rebuilt here. Wowhead pages are
cached in data/cache (stale copies are used if Wowhead is unreachable).
"""
import collections
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

CACHE = os.environ.get('SR_CACHE_DIR') or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'cache')
GUIDE = 'https://www.wowhead.com/forever/guide/'
TOOLTIP = 'https://nether.wowhead.com/forever/tooltip/item/'
ARMORY = 'https://worldofwarcraft.blizzard.com/en-us/forever/{region}/armory/character/{slug}'
GUILD_PAGE = 'https://worldofwarcraft.blizzard.com/en-us/forever/{region}/armory/guild/{slug}'
GRAPHQL = 'https://worldofwarcraft.blizzard.com/en-us/graphql'
# The armory guild page's own roster query. Blizzard only accepts registered queries, so this ID can go stale when they
# update their site; to refresh it, copy sha256Hash from the GetGuildRoster request the page makes.
ROSTER_QUERY = '5f32b85faa248d321a08645d470fb38b82be64b9abd8b5b5fd2816620546794b'
SOFTRES_CSV = 'https://softres.it/api/raid/{id}/csv'
DAY = 86400
MAX_BYTES = 8 << 20
FETCHES_PER_MIN = 900             # ceiling on outgoing requests, across all users
_locks, _locks_guard = {}, threading.Lock()
_slots, _recent = threading.BoundedSemaphore(6), collections.deque()
_armory_cache, _softres_cache = {}, {}


class WebError(Exception):
    pass


def fetch(url, data=None, headers=None):
    with _locks_guard:
        now = time.monotonic()
        while _recent and now - _recent[0] > 60:
            _recent.popleft()
        if len(_recent) >= FETCHES_PER_MIN:
            raise WebError('Too many lookups right now. Try again in a minute.')
        _recent.append(now)
    req = urllib.request.Request(url, data, {'User-Agent': 'Mozilla/5.0', 'Accept': '*/*', **(headers or {})})
    try:
        with _slots, urllib.request.urlopen(req, timeout=20) as r:
            return r.read(MAX_BYTES).decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raise WebError(f'{urllib.parse.urlsplit(url).netloc} returned HTTP {e.code}') from e
    except OSError as e:
        raise WebError(f"couldn't reach {urllib.parse.urlsplit(url).netloc}: {e}") from e


def cached(key, max_age, load):
    """JSON cache. `load()` returns the value; on WebError an older copy is used if there is one."""
    path = os.path.join(CACHE, key + '.json')
    with _locks_guard:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        old = None
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as f:
                    old = json.load(f)
            except ValueError:
                old = None
            if old is not None and time.time() - os.path.getmtime(path) < max_age:
                return old
        try:
            val = load()
        except WebError:
            if old is not None:
                return old
            raise
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(val, f)
        os.replace(path + '.tmp', path)
        return val


# ---------------------------------------------------------------- Wowhead

def guide_markup(path):
    """The BBCode-like source of a Wowhead Forever guide, e.g. 'classes/warlock/affliction/bis-gear'."""
    def load():
        page = fetch(GUIDE + path)
        m = re.search(r'WH\.markup\.printHtml\(("(?:[^"\\]|\\.)*")', page, re.S)
        if not m:
            raise WebError(f'Wowhead guide {path} has an unexpected layout')
        return json.loads(m.group(1))
    return cached('guide_' + path.replace('/', '_'), DAY, load)


def tooltip(item_id):
    """Raw Wowhead tooltip HTML + name for an item ({} if Wowhead doesn't know it)."""
    def load():
        try:
            d = json.loads(fetch(f'{TOOLTIP}{int(item_id)}'))
        except WebError as e:
            if '404' in str(e):
                return {}
            raise
        return {'name': d['name'], 'quality': d.get('quality'), 'tooltip': d.get('tooltip', '')} if 'name' in d else {}
    return cached(f'item/{int(item_id)}', 7 * DAY, load)


def prefetch(ids):
    """Warm the tooltip cache a few at a time."""
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(tooltip, sorted(set(ids))))


# ---------------------------------------------------------------- Blizzard armory

GEAR_SLOTS = {'head': 'head', 'neck': 'neck', 'shoulder': 'shoulder', 'back': 'back', 'chest': 'chest', 'wrist': 'wrist',
              'hand': 'hands', 'waist': 'waist', 'leg': 'legs', 'foot': 'feet', 'leftFinger': 'finger1',
              'rightFinger': 'finger2', 'leftTrinket': 'trinket1', 'rightTrinket': 'trinket2', 'weapon': 'mainhand',
              'offhand': 'offhand', 'ranged': 'ranged'}


def armory_ref(text):
    """(region, slug) from an armory link, or from a plain 'First Last' name (US)."""
    text = urllib.parse.unquote(text.strip())
    region = 'us'
    if '/' in text:
        m = re.search(r'(?:^|[/.])(us|eu|kr|tw)/', text, re.I)
        region = m.group(1).lower() if m else 'us'
        path = re.split(r'[?#]', text)[0].rstrip('/')
        slug = path.rsplit('/', 1)[-1]
    else:
        slug = '-'.join(text.split())
    slug = slug.lower()
    if not re.fullmatch(r"[^\W\d_]+(?:-[^\W\d_]+)+", slug):
        raise WebError("That doesn't look like a Forever character. Paste a link like "
                       'worldofwarcraft.blizzard.com/en-us/forever/us/armory/character/first-last, or type "First Last".')
    return region, slug


def parse_armory(page):
    i = page.find('model = {')
    if i < 0:
        raise WebError('The armory page has an unexpected layout')
    model = json.JSONDecoder().raw_decode(page[i + 8:])[0]
    ch = next((m['initialState']['character'] for m in model.get('reactMounts', [])
               if (m.get('initialState') or {}).get('character')), None)
    if not ch:
        raise WebError('Character not found on the armory')
    gear = {}
    for k, slot in GEAR_SLOTS.items():
        it = (ch.get('gear') or {}).get(k)
        if it:
            gear[slot] = {'id': it['id'], 'name': it.get('name', ''),
                          'stats': {s['type']['type']: s['value'] for s in it.get('stats') or []}}
    specs = [(s['id'], s.get('spentPoints') or 0) for s in ch.get('specs') or []]
    return {'name': ' '.join(x for x in (ch.get('name'), ch.get('surname')) if x), 'level': ch.get('level'),
            'class': ch['class']['slug'], 'guild': (ch.get('guild') or {}).get('name'),
            'updated': ((ch.get('lastUpdatedTimestamp') or {}).get('epoch') or 0) // 1000,
            'gear': gear, 'tree': max(specs, key=lambda s: s[1])[0] if any(p for _, p in specs) else None}


def armory(text):
    region, slug = armory_ref(text)
    hit = _armory_cache.get((region, slug))
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    url = ARMORY.format(region=region, slug=urllib.parse.quote(slug))
    try:
        page = fetch(url)
    except WebError as e:
        if re.search('HTTP (404|500)', str(e)):   # unknown names come back as a 500
            raise WebError(f'Couldn\'t find "{slug}" on the {region.upper()} armory. Check the spelling; characters show up '
                           'from level 10, after logging out.') from e
        raise
    char = dict(parse_armory(page), url=url)
    if len(_armory_cache) > 500:
        _armory_cache.clear()
    _armory_cache[region, slug] = (time.time(), char)
    return char


def parse_roster(d):
    try:
        out = []
        for m in d['data']['Guild']['roster']:
            c = m['character']
            out.append({'name': ' '.join(x for x in (c['name'], c.get('surname')) if x), 'class': (c.get('class') or {}).get('slug') or '',
                        'level': c.get('level') or 0})
    except (KeyError, TypeError) as e:
        raise WebError("Couldn't read the guild roster from the armory") from e
    if not out:
        raise WebError('The armory lists no members for that guild')
    return sorted(out, key=lambda c: c['name'].lower())


def guild_roster(name, region='us'):
    """[{'name', 'class', 'level'}] for a Forever guild, from the Blizzard armory (refreshed hourly)."""
    slug = '-'.join(re.findall(r'\w+', name.lower().replace("'", '')))

    def load():
        body = {'operationName': 'GetGuildRoster', 'extensions': {'persistedQuery': {'version': 1, 'sha256Hash': ROSTER_QUERY}},
                'variables': {'guild': {'nameSlug': slug, 'region': region}, 'showMessageOfTheDay': False, 'showRoles': False}}
        page = GUILD_PAGE.format(region=region, slug=urllib.parse.quote(slug))   # the referring page selects the game version
        raw = fetch(GRAPHQL, json.dumps(body).encode(), {'Content-Type': 'application/json', 'Referer': page})
        try:
            return parse_roster(json.loads(raw))
        except ValueError as e:
            raise WebError("Couldn't read the guild roster from the armory") from e
    return cached(f'roster_{region}_{slug}', 3600, load)


# ---------------------------------------------------------------- softres.it

def softres_csv(text):
    """CSV export for a softres.it raid link."""
    m = re.search(r'softres\.it/(?:raid/)?([A-Za-z0-9]+)', text)
    if not m:
        raise WebError('Not a softres.it raid link')
    hit = _softres_cache.get(m.group(1))
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        raw = fetch(SOFTRES_CSV.format(id=m.group(1)))
    except WebError as e:
        raise WebError(f"Couldn't load that softres.it list ({e}). Use Export → CSV on softres.it and paste it here.") from e
    if raw.lstrip().startswith('"') and '\\n' in raw:  # JSON-encoded string
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    if len(_softres_cache) > 100:
        _softres_cache.clear()
    _softres_cache[m.group(1)] = (time.time(), html.unescape(raw))
    return _softres_cache[m.group(1)][1]

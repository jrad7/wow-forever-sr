"""Soft-reserve planner: which raid drops are worth reserving for a character.

value of a reserve = P(boss dies) x P(item drops) x upgrade over current gear x (P(win) with SR - P(win) without SR)

Rankings, drop chances and loot tables come from Wowhead's WoW Forever guides, gear from the Blizzard armory or the caller.
Uses no local game files: the dashboard adds those in softres.py, and sr-site/ runs this module on its own.
"""
import csv
import io
import itertools
import re
from functools import lru_cache

from . import webdata as W

# ---------------------------------------------------------------- raids

RAIDS = {  # boss order as softres.it lists it; `path` = Wowhead loot guide
    'barrow': {'name': 'Barrow Deeps', 'size': 10, 'path': 'raids/barrow-deeps/rewards-loot-item-levels',
               'match': ('barrow deeps',),
               'bosses': ['Chillhowl', 'Elder Tangleclaw', 'Khalith the Dreadspinner', 'Well of Sorrow', 'Amethrax',
                          "Del'lynar Songwood", 'Ravus and Darlissa', 'Sonya Darkhallow', 'Umbrinoth'],
               'locked': ["Del'lynar Songwood", 'Ravus and Darlissa', 'Sonya Darkhallow', 'Umbrinoth']},
    'hyjal': {'name': 'Hyjal Summit', 'size': 20, 'path': 'raids/hyjal-summit/rewards-loot-item-levels',
              'match': ('hyjal summit',),
              'bosses': ['Bandalar', 'Ancient of Decay', 'Time-Lost Battalion', 'Sylvestris Dusksong', 'Old Gloomlurker',
                         'Gharalis the Abyssal', 'Kathris the Haunted', 'Anara Chillwind', 'Elder Minderel',
                         'Tracker Stillwind', 'Council of Thorns', 'Nythus the Dreambound', 'The Wild King'],
              'locked': []},
    'onyxia': {'name': "Onyxia's Lair", 'size': 40, 'path': 'raids/onyxias-lair-overview', 'match': ("onyxia's lair",),
               'bosses': ['Onyxia'], 'locked': []},
}
TRASH = 'Trash'
# Tier tokens: slot -> (raid, boss, {token family: item id}).
_FAMILY = {c: f for f, cs in {'Warden': 'hunter mage druid', 'Sentinel': 'paladin rogue priest',
                              'Harbinger': 'warrior shaman warlock'}.items() for c in cs.split()}
_T = [('chest', 'hyjal', 'The Wild King', 279024), ('shoulder', 'hyjal', 'Kathris the Haunted', 279028),
      ('head', 'onyxia', 'Onyxia', 279031), ('hands', 'barrow', 'Ravus and Darlissa', 279034),
      ('legs', 'barrow', 'Sonya Darkhallow', 279037), ('feet', 'hyjal', 'Tracker Stillwind', 279040)]
TOKENS = {slot: {'raid': r, 'boss': b, 'ids': {f: base + i for i, f in enumerate(('Warden', 'Sentinel', 'Harbinger'))}}
          for slot, r, b, base in _T}
TOKEN_IDS = {i for t in TOKENS.values() for i in t['ids'].values()}
DEFAULT_DROP, TOKEN_DROP, TRASH_DROP = 0.12, 0.5, 0.02   # only when Wowhead shows no drop chance yet

# ---------------------------------------------------------------- specs

# Approximate value of each stat in the spec's own currency: 1 = 1 spell power / healing / attack power (tanks: 1 stamina).
# Percent stats are per 1%. Wowhead's own rating of an item is blended in where it has one.
_CASTER = dict(unit='spell power', sp=1, hit=11, crit=8, haste=8, int=.2, spi=.1, mp5=.4, pierce=.4, sta=.05)
_HEAL = dict(unit='healing', heal=1, crit=9, haste=8, int=.5, spi=.35, mp5=3, sta=.05)
_PHYS = dict(unit='attack power', ap=1, hit=20, crit=24, haste=16, sta=.1, wskill=4, exp=18)
_TANK = dict(unit='stamina', sta=1, armor=.06, defense=1.5, dodge=14, parry=14, blockpct=5, block=.3, agi=.8, str=.5,
             ap=.15, hit=7, crit=4, exp=8, mh=2)


def _c(**kw):
    return dict(_CASTER, **kw)


def _p(**kw):
    return dict(_PHYS, **kw)


SPECS = {  # key -> label, class, talent tree index, Wowhead path, weights
    'druid-balance': ('Balance', 0, 'balance/bis-gear', _c(arcane=.55, nature=.45)),
    'druid-feral-dps': ('Feral (DPS)', 1, 'feral/bis-gear-dps', _p(str=2.4, agi=1.8)),
    'druid-feral-tank': ('Feral (tank)', 1, 'feral/bis-gear-tank', dict(_TANK, armor=.12, mh=0, parry=0, block=0, blockpct=0)),
    'druid-restoration': ('Restoration', 2, 'restoration/bis-gear', _HEAL),
    'hunter-beast-mastery': ('Beast Mastery', 0, 'beast-mastery/bis-gear', _p(agi=2.5, int=.1, rng=14)),
    'hunter-marksmanship': ('Marksmanship', 1, 'marksmanship/bis-gear', _p(agi=2.7, int=.1, rng=14)),
    'hunter-survival': ('Survival', 2, 'survival/bis-gear', _p(agi=2.8, int=.1, rng=10, mh=7)),
    'mage-arcane': ('Arcane', 0, 'arcane/bis-gear', _c(arcane=.95, int=.35)),
    'mage-fire': ('Fire', 1, 'fire/bis-gear', _c(fire=.95, crit=10)),
    'mage-frost': ('Frost', 2, 'frost/bis-gear', _c(frost=.95)),
    'paladin-holy': ('Holy', 0, 'holy/bis-gear', dict(_HEAL, crit=12)),
    'paladin-protection': ('Protection', 1, 'protection/bis-gear', dict(_TANK, sp=.5, holy=.5, int=.1)),
    'paladin-retribution': ('Retribution', 2, 'retribution/bis-gear', _p(str=2.2, agi=1.2, sp=.4, holy=.4, mh=14)),
    'priest-discipline': ('Discipline', 0, 'discipline/bis-gear', _HEAL),
    'priest-holy': ('Holy', 1, 'holy/bis-gear', dict(_HEAL, spi=.5)),
    'priest-shadow': ('Shadow', 2, 'shadow/bis-gear', _c(shadow=.98, crit=5, spi=.15)),
    'rogue-assassination': ('Assassination', 0, 'assassination/bis-gear', _p(str=1.1, agi=2, mh=14, oh=7)),
    'rogue-combat': ('Combat', 1, 'combat/bis-gear', _p(str=1.1, agi=1.9, mh=14, oh=9)),
    'rogue-subtlety': ('Subtlety', 2, 'subtlety/bis-gear', _p(str=1.1, agi=2.1, mh=14, oh=6)),
    'shaman-elemental': ('Elemental', 0, 'elemental/bis-gear', _c(nature=.95)),
    'shaman-enhancement': ('Enhancement', 1, 'enhancement/bis-gear', _p(str=2.1, agi=1.4, sp=.3, mh=14, oh=7)),
    'shaman-restoration': ('Restoration', 2, 'restoration/bis-gear', _HEAL),
    'warlock-affliction': ('Affliction', 0, 'affliction/bis-gear', _c(shadow=.95, fire=.05, crit=6)),
    'warlock-demonology': ('Demonology', 1, 'demonology/bis-gear', _c(shadow=.92, fire=.05, hit=13)),
    'warlock-destruction': ('Destruction', 2, 'destruction/bis-gear', _c(shadow=.85, fire=.15, crit=9)),
    'warrior-arms': ('Arms', 0, 'arms/bis-gear', _p(str=2.2, agi=1.2, mh=14)),
    'warrior-fury': ('Fury', 1, 'fury/bis-gear', _p(str=2.2, agi=1.2, mh=14, oh=8)),
    'warrior-protection': ('Protection', 2, 'protection/bis-gear', _TANK),
}
CLASS_IDS = {1: 'warrior', 2: 'paladin', 3: 'hunter', 4: 'rogue', 5: 'priest', 7: 'shaman', 8: 'mage', 9: 'warlock', 11: 'druid'}
DUAL_WIELD = {k for k, v in SPECS.items() if v[3].get('oh')}


def spec_weights(spec, build=None):
    w = dict(SPECS[spec][3])
    if spec == 'warlock-demonology' and build == 'Fire':
        w.update(shadow=.2, fire=.8, hit=12)
    return w


# ---------------------------------------------------------------- items

SLOT_NAMES = {'Head': 'head', 'Neck': 'neck', 'Shoulder': 'shoulder', 'Back': 'back', 'Chest': 'chest', 'Wrist': 'wrist',
              'Hands': 'hands', 'Waist': 'waist', 'Legs': 'legs', 'Feet': 'feet', 'Finger': 'finger', 'Trinket': 'trinket',
              'Two-Hand': 'twohand', 'Main Hand': 'mainhand', 'One-Hand': 'onehand', 'Off Hand': 'offhand',
              'Held In Off-hand': 'offhand', 'Shield': 'offhand', 'Ranged': 'ranged', 'Thrown': 'ranged', 'Relic': 'ranged',
              'Ranged Right': 'ranged'}
_NUM = r'\+?\s*([\d.]+)'
_EFFECTS = [  # (regex, stat keys)
    (r'chance to hit(?: with \w+ ?\w*)? by ' + _NUM, ('hit',)),
    (r'critical strike(?: with \w+ ?\w*)? by ' + _NUM, ('crit',)),
    (r'(?:attack speed|casting speed|haste)[^.%]*? by ' + _NUM, ('haste',)),
    (r'dodged or parried by ' + _NUM, ('exp',)),
    (r'chance to dodge an attack by ' + _NUM, ('dodge',)),
    (r'chance to parry an attack by ' + _NUM, ('parry',)),
    (r'chance to block attacks[^.]*? by ' + _NUM, ('blockpct',)),
    (r'block value of your shield by ' + _NUM, ('block',)),
    (r'(?:increased defense|defense(?: skill)?(?: by)?) ' + _NUM, ('defense',)),
    (r'damage and healing done by magical spells and effects by up to ' + _NUM, ('sp', 'heal')),
    (r'healing done by up to (\d+) and damage done by up to (\d+)', ('heal', 'sp')),
    (r'spell damage and healing by up to ' + _NUM, ('sp', 'heal')),
    (r'damage done by magical spells and effects by up to ' + _NUM, ('sp',)),
    (r'healing done by spells and effects by up to ' + _NUM, ('heal',)),
    (r'spells pierce ' + _NUM, ('pierce',)),
    (r'(\d+) mana per 5 sec', ('mp5',)),
    (r'increased (?:swords|axes|daggers|maces|bows|guns|fist weapons|two-handed \w+) ' + _NUM, ('wskill',)),
]
_SCHOOLS = 'arcane fire frost holy nature shadow'.split()
_CONDITIONAL = re.compile(r'\b(against|versus|when fighting|to undead|to demons|to beasts|to elementals|to dragonkin|to humanoids|to giants|while in|in cat,)\b', re.I)


def _text(s):
    s = s.replace('&lt;', '<').replace('&gt;', '>').replace('&nbsp;', ' ').replace('&amp;', '&')
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]*>', '', s)).strip()


def parse_tooltip(item_id, raw):
    """Slot, stats, drop source and class restriction from a Wowhead tooltip."""
    t = raw.get('tooltip', '')
    out = {'id': int(item_id), 'name': raw.get('name') or f'Item {item_id}', 'quality': raw.get('quality') or 0, 'slot': None,
           'stats': {}, 'unvalued': [], 'dropChance': None, 'classes': [], 'setSize': int((re.search(r'item-set=\d+.*?\(0/(\d+)\)', t, re.S) or [0, 0])[1]),
           'known': bool(raw)}
    out['pvp'] = '(Rank ' in t
    m = re.search(r'<!--scstart(\d+):(-?\d+)-->', t)
    out['type'] = (int(m.group(1)), int(m.group(2))) if m else None
    m = re.search(r'<!--ilvl-->(\d+)', t)
    out['ilvl'] = int(m.group(1)) if m else 0
    m = re.search(r'<table width="100%"><tr><td>([^<]+)</td>', t)
    out['slot'] = SLOT_NAMES.get(m.group(1).strip()) if m else None
    m = re.search(r'wowhead-tooltip-item-classes">(.*?)</div>', t)
    if m:
        out['classes'] = [c.strip().lower() for c in _text(m.group(1)).replace('Classes:', '').split(',')]
    m = re.search(r'Drop Chance: ([\d.]+)%', t)
    if m:
        out['dropChance'] = float(m.group(1)) / 100
    m = re.search(r'Dropped by: ([^<]+)', t)
    out['droppedBy'] = _text(m.group(1)) if m else None

    st = out['stats']

    def add(k, v):
        st[k] = round(st.get(k, 0) + float(v), 3)

    # Everything after the set name ("(0/6)") is set bonuses, not this item's stats.
    body = re.split(r'item-set=', t)[0]
    m = re.search(r'<!--amr-->(\d+)', body)
    if m:
        add('armor', m.group(1))
    m = re.search(r'\(([\d.]+) damage per second\)', _text(body))
    if m:
        add('dps', m.group(1))
    for k, name in (('sta', 'Stamina'), ('int', 'Intellect'), ('spi', 'Spirit'), ('str', 'Strength'), ('agi', 'Agility')):
        for v in re.findall(r'<!--stat\d+-->\+?(-?\d+) ' + name, body):
            add(k, v)
    for v in re.findall(r'(\d+) Block\b', _text(body)):
        add('block', v)
    for part in re.split(r'<br\s*/?>|</div>|</td>', body):
        line = _text(part)
        if not re.match(r'(Equip|Use|Chance on hit|Restores|\+)', line):
            continue
        low = line.lower()
        proc = bool(re.search(r'chance on |have a (?:\w+ )?chance|(?:equip:|%) chance to|chance to strike', low))
        if low.startswith(('use:', 'chance on hit')) or proc or _CONDITIONAL.search(low):
            out['unvalued'].append(line)
            # "...by up to 8. This effect is tripled in Forest areas": the base part still counts.
            if not low.startswith('equip') or proc or _CONDITIONAL.search(low.split('. ')[0]):
                continue
            low = low.split('. ')[0]
        hit = False
        for rx, keys in _EFFECTS:
            mm = re.search(rx, low)
            if mm:
                vals = mm.groups() if len(mm.groups()) == len(keys) else mm.groups() * len(keys)
                for k, v in zip(keys, vals):
                    add(k, v.rstrip('.'))
                hit = True
                break
        if not hit:
            mm = re.search(r'damage done by (\w+) spells and effects by up to (\d+)', low)
            if mm and mm.group(1) in _SCHOOLS:
                add(mm.group(1), mm.group(2))
                hit = True
        if not hit:
            mm = re.search(r'\+ ?(\d+) (?:ranged )?attack power(?! in)', low) or re.search(r'attack power by (\d+)', low)
            if mm:
                add('ap', mm.group(1))
                hit = True
        if not hit and low.startswith('equip') and line not in out['unvalued']:
            out['unvalued'].append(line)
    return out


@lru_cache(4096)
def item(item_id):
    return parse_tooltip(item_id, W.tooltip(item_id))


def ep(it, w):
    """Stat value of an item in the spec's currency."""
    st = it['stats']
    v = sum(st.get(k, 0) * w.get(k, 0) for k in st if k != 'dps')
    dps = st.get('dps', 0)
    if dps:
        v += dps * {'ranged': w.get('rng', 0), 'offhand': w.get('oh', 0)}.get(it['slot'], w.get('mh', 0))
    return v


# ---------------------------------------------------------------- Wowhead guides

_ROW = re.compile(r'\[tr[^\]]*\](.*?)\[/tr\]', re.S)
_CELL = re.compile(r'\[td[^\]]*\](.*?)\[/td\]', re.S)
_ITEM = re.compile(r'\[item=(\d+)')


def _strip(s):
    s = re.sub(r'\[icon name=side_[^\]]*\]\[/icon\]', ' ', s)
    return re.sub(r'\s+', ' ', re.sub(r'\[[^\]]*\]', ' ', s)).strip()


# Fraction of the slot's best item each Wowhead rating is taken to be worth (used when the guide gives no simulated gain).
RATING = {'BiS': 1.0, 'Great': .93, 'Good': .85, 'Pre-raid BiS': .82, 'Optional': .74, 'Situational': .6}


# Warlock guides define ratings by simulated DPS lost: Great <=0.4%, Good <=0.8%, Optional <=1.5%. Midpoints, in spell power
# at the guide's 0.08% DPS per point.
SIM_BEHIND = {'BiS': 0, 'Great': 3, 'Good': 7.5, 'Optional': 14, 'Pre-raid BiS': 19}


def rating(text):
    """Normalise a guide's rank cell ("BiS Raid BiS (set)", "Near BiS", "Okay Hit", ...) or None if it isn't a rank."""
    t = re.sub(r'^defensive ', '', text.lower())
    if re.match(r'(alternative\s*)?(pre|budget)', t):
        return 'Pre-raid BiS'
    if re.match(r'(general |raid |alternative |shadow |fire )?bis\b', t):
        if re.match(r'bis\W*(vs|against|in|dwarf|\((?!set))', t):
            return 'Situational'
        return 'BiS'
    for rx, r in ((r'(near|almost|offensive) bis|(offensive )?great|amazing', 'Great'), (r'(offensive )?good', 'Good'),
                  (r'option|okay|alternative|bare minimum|decent|fine|hit option', 'Optional'), (r'situational|against', 'Situational')):
        if re.match(rx, t):
            return r
    return None


def parse_bis(markup):
    """{'builds': [...], 'ranks': {item: {rating, text, order}}, 'sims': {build: {item: delta}}, 'baseline': {item: text}}"""
    ranks, baseline, pending, order = {}, {}, set(), 0
    for m in re.finditer(r'\[h([23])[^\]]*\](.*?)\[/h\1\](.*?)(?=\[h[23][ \]]|\Z)', markup, re.S):
        title = _strip(m.group(2)).lower()
        if not title.startswith('best ') or 'enchant' in title or 'set overview' in title:
            continue
        for row in _ROW.findall(m.group(3)):
            cells = _CELL.findall(row)
            if len(cells) < 2 or '[item=' not in cells[1]:
                continue
            text = _strip(cells[0])
            r = rating(text)
            if not r:
                continue
            if 'pre-raid' in text.lower():
                for i in _ITEM.findall(cells[1])[:1]:
                    baseline[int(i)] = text
            if len(cells) > 2 and re.search(r'not confirmed|unknown', _strip(cells[2]), re.I):
                pending.update(map(int, _ITEM.findall(cells[1])[:1]))
            for i in map(int, _ITEM.findall(cells[1])):
                order += 1
                old = ranks.get(i)
                if i not in TOKEN_IDS and (old is None or RATING[r] > RATING[old['rating']]):
                    ranks[i] = {'rating': r, 'text': text, 'order': order}
    # Warlock guides list raid drops with their simulated gain over the pre-raid item, per build.
    sims, builds = {}, []
    i = markup.find('Loot Priority by Raid[/h3]')
    if i >= 0:
        sec = markup[i:]
        j = sec.find('[h3', 30)
        cols = []
        for row in _ROW.findall(sec[:j] if j > 0 else sec):
            cells = _CELL.findall(row)
            if not _ITEM.search(cells[0] if cells else ''):
                heads = [_strip(c) for c in cells]
                if 'Item' in heads:
                    cols = [(k, '' if h.startswith('vs.') else h) for k, h in enumerate(heads) if k >= 3 and h != 'Rating']
                    builds = [h for _, h in cols if h]
                continue
            iid = int(_ITEM.search(cells[0]).group(1))
            for k, build in cols:
                txt = _strip(cells[k]) if k < len(cells) else ''
                mm = re.search(r'([+\-−])(\d+) Spell Power', txt)
                if mm or 'even' in txt.split():
                    delta = 0 if not mm else int(mm.group(2)) * (1 if mm.group(1) == '+' else -1)
                    sims.setdefault(build, {})[iid] = delta
                rt = rating(txt)
                if rt and build:
                    ranks.setdefault(iid, {'rating': rt, 'text': rt, 'order': 9999}).setdefault('byBuild', {})[build] = rt
    return {'builds': builds, 'ranks': ranks, 'sims': sims, 'baseline': baseline, 'pending': pending}


def parse_loot(markup):
    """{item: boss heading} from a Wowhead raid loot guide."""
    out = {}
    i = max(markup.find('Loot by Boss in'), markup.find('Onyxia Loot Table'), 0)
    boss = None
    for m in re.finditer(r'\[h3[^\]]*\](.*?)\[/h3\]|\[tr[^\]]*\]\[td[^\]]*\][^\n]*?\[item=(\d+)|\[h2', markup[max(i - 40, 0):]):
        if m.group(0).startswith('[h2') and out:
            break
        if m.group(1) is not None:
            boss = _strip(m.group(1))
        elif boss and m.group(2):
            out.setdefault(int(m.group(2)), boss)
    return out


def loot_table():
    """{item id: (raid key, boss)} for all raids."""
    out = {}
    for key, raid in RAIDS.items():
        for iid, boss in parse_loot(W.guide_markup(raid['path'])).items():
            b = TRASH if 'trash' in boss.lower() else next(
                (x for x in raid['bosses'] if x.lower() == boss.lower() or x.lower().split()[0] == boss.lower().split()[0]), boss)
            out[iid] = (key, b)
    for slot, t in TOKENS.items():
        for i in t['ids'].values():
            out[i] = (t['raid'], t['boss'])
    return out


def token_for(it):
    """The token that turns into this tier piece, or None."""
    # Tier 1 sets have 6 pieces (dungeon sets have 8); the crafted versions of tier pieces are item level 60.
    if it['setSize'] == 6 and not it['pvp'] and len(it['classes']) == 1 and it['quality'] == 4 and it['ilvl'] >= 65 and it['slot'] in TOKENS:
        fam = _FAMILY.get(it['classes'][0])
        return TOKENS[it['slot']]['ids'].get(fam)
    return None


# What each class can use: heaviest armor subclass (1 cloth .. 4 plate), weapon subclasses, shields, relic subclass.
_WEAPONS = {'warrior': {0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 13, 15, 16, 18}, 'paladin': {0, 1, 4, 5, 6, 7, 8},
            'hunter': {0, 1, 2, 3, 6, 7, 8, 10, 13, 15, 18}, 'rogue': {2, 3, 4, 7, 13, 15, 16, 18}, 'priest': {4, 10, 15, 19},
            'shaman': {0, 1, 4, 5, 10, 13, 15}, 'mage': {7, 10, 15, 19}, 'warlock': {7, 10, 15, 19}, 'druid': {4, 5, 10, 13, 15}}
_ARMOR = {'warrior': 4, 'paladin': 4, 'hunter': 3, 'shaman': 3, 'rogue': 2, 'druid': 2, 'priest': 1, 'mage': 1, 'warlock': 1}
_RELIC = {'paladin': 7, 'druid': 8, 'shaman': 9}


def usable(it, cls):
    if it['classes']:
        return cls in it['classes']
    if not it['type']:
        return it['slot'] in ('neck', 'finger', 'trinket', 'back')
    c, sub = it['type']
    if c == 2:
        return sub in _WEAPONS[cls]
    if c == 4 and it['slot'] in ('neck', 'finger', 'trinket', 'back') or it['slot'] == 'offhand' and sub <= 0:
        return True
    if c == 4 and sub == 6:
        return cls in ('warrior', 'paladin', 'shaman')
    return c == 4 and (0 < sub <= _ARMOR[cls] or sub == _RELIC.get(cls))


# ---------------------------------------------------------------- characters

def spec_for(cls, tree):
    return next((k for k, v in SPECS.items() if k.split('-')[0] == cls and v[1] == tree), None) if tree is not None else None


_ARMORY_TREES = {'shadow-magic': 'shadow', 'feral-combat': 'feral-dps', 'elemental-combat': 'elemental'}


def armory_character(ref):
    """Character dict for plan() from an armory link or 'First Last'."""
    c = dict(W.armory(ref))
    tree = _ARMORY_TREES.get(c['tree'], c['tree'])
    c['spec'] = next((k for k in SPECS if tree and k.startswith(f"{c['class']}-{tree}")), None)
    c['bags'] = set()
    c['source'] = 'armory'
    return c


def default_kill_chances(key, history):
    """Starting guess per boss: high if you've killed it, 0 if it's behind an unopened lock, else fading with depth."""
    raid, h = RAIDS[key], history.get(key, {})
    out = {}
    n = len(raid['bosses'])
    for i, b in enumerate(raid['bosses']):
        if h.get(b, {}).get('kills'):
            out[b] = .95
        elif b in raid['locked']:
            out[b] = 0.0
        elif h.get(b, {}).get('tries'):
            out[b] = .4
        else:
            out[b] = round(.9 - .6 * i / max(n - 1, 1), 2)
    return out


def spec_list():
    return [{'key': k, 'class': k.split('-')[0], 'label': v[0]} for k, v in SPECS.items()]


def raid_list(history=None):
    out = []
    for k, r in RAIDS.items():
        kills = default_kill_chances(k, history or {})
        out.append({'key': k, 'name': r['name'], 'size': r['size'], 'locked': r['locked'],
                    'bosses': [{'name': b, 'kill': kills[b], **(history or {}).get(k, {}).get(b, {'kills': 0, 'tries': 0})}
                               for b in r['bosses']]})
    return out


# ---------------------------------------------------------------- SR list

MAX_SR_ROWS, MAX_SR_STRANGERS = 400, 60   # bounds how many item lookups one pasted list can cause

def parse_sr(text):
    """[(player, item id or None, item name)] and warnings, from a softres.it CSV or 'Player - Item' lines."""
    text = (text or '').strip().lstrip('\ufeff')
    if not text:
        return [], []
    first = text.splitlines()[0]
    delim = '\t' if '\t' in first else ';' if first.count(';') > first.count(',') else ','
    head = [re.sub(r'[^a-z]', '', h.lower()) for h in next(csv.reader([first], delimiter=delim))]

    def col(*names):
        return next((head.index(n) for n in names if n in head), None)
    ci, cid, cn = col('item', 'itemname'), col('itemid', 'id'), col('name', 'ridername', 'raidername', 'player', 'character')
    rows, bad = [], []
    if cn is not None and (cid is not None or ci is not None):
        for r in list(csv.reader(io.StringIO(text), delimiter=delim))[1:]:
            if not any(x.strip() for x in r):
                continue
            get = lambda k: r[k].strip() if k is not None and k < len(r) else ''
            iid = get(cid)
            if get(cn) and (iid.isdigit() or get(ci)):
                rows.append((get(cn), int(iid) if iid.isdigit() else None, get(ci)))
            else:
                bad.append(delim.join(r))
    else:
        for ln in filter(None, map(str.strip, text.splitlines())):
            m = re.match(r'(.+?)\s*(?:\t|:|,|\s[-–|]\s)\s*(.+)$', ln)
            if not m:
                bad.append(ln)
                continue
            for part in re.split(r'\s*[,;]\s*(?=[A-Z\d\[])', m.group(2)):
                part = part.strip(' []')
                mm = re.search(r'item[=:](\d+)', part) or re.fullmatch(r'(\d{4,})', part)
                rows.append((m.group(1).strip(), int(mm.group(1)) if mm else None, part))
    return rows, ([f"Couldn't read {len(bad)} SR line(s): " + '; '.join(b[:40] for b in bad[:3])] if bad else [])


def _norm(s):
    return re.sub(r'[^\w]', '', s.lower())


def _same_player(a, b):
    """softres names may be just the first name, or joined differently."""
    a, b = a.lower().split(), b.lower().split()
    return bool(a and b) and (_norm(''.join(a)) == _norm(''.join(b)) or (min(len(a), len(b)) == 1 and a[0] == b[0]))


# ---------------------------------------------------------------- scoring

class Valuer:
    """Value of any item for one spec, in the spec's currency."""

    def __init__(self, guide, w, build):
        self.g, self.w, self.build = guide, w, build
        self.sims = guide['sims'].get(build or '', {})
        self.ranked = {i: item(i) for i in guide['ranks']}
        self.anchor, self.base = {}, {}
        for i, it in self.ranked.items():
            s = it['slot']
            if s and self.rate(i) == 'BiS':
                self.anchor[s] = max(self.anchor.get(s, 0), ep(it, w))
        for i, it in self.ranked.items():   # nothing rated BiS has stats we can read: fall back to the best-looking item
            s = it['slot']
            if s and not self.anchor.get(s):
                self.anchor[s] = max((ep(x, w) for x in self.ranked.values() if x['slot'] == s), default=0)
        # A guide whose best weapon is a two-hander is ranking it above main hand + off-hand pairs, not just main hands.
        weapons = {it['slot'] for i, it in self.ranked.items() if self.rate(i) == 'BiS'}
        if w['unit'] in ('spell power', 'healing') and 'twohand' in weapons and not weapons & {'mainhand', 'onehand'}:
            one = max(self.anchor.get('mainhand', 0), self.anchor.get('onehand', 0))
            self.anchor['twohand'] = max(self.anchor['twohand'], one + self.anchor.get('offhand', 0) if one else 0)
        floor = {'spell power': 25, 'healing': 45, 'attack power': 50, 'stamina': 20}[w['unit']]
        self.anchor['trinket'] = max(self.anchor.get('trinket', 0), floor)
        for i in guide['baseline']:
            it = self.ranked.get(i)
            if it and it['slot'] and self.is_base(i):
                v = ep(it, w)
                self.base[it['slot']] = min(self.base.get(it['slot'], v), v)
        self.sim_top = {}
        for i, d in self.sims.items():
            s = item(i)['slot']
            best, great = self.sim_top.get(s, (d, None))
            if self.rate(i) == 'Great':
                great = d if great is None else max(great, d)
            self.sim_top[s] = (max(best, d), great)

    def is_base(self, i):
        """Is this the pre-raid item the guide's simulated gains are measured from (for this build)?"""
        t = self.g['baseline'][i].lower()
        others = [b.lower() for b in self.g['builds'] if b != self.build]
        return ('realistic' in t or 'pre-raid bis' in t) and not any(f'{b} pre-raid' in t for b in others)

    def rate(self, i):
        r = self.g['ranks'].get(i)
        return (r.get('byBuild', {}).get(self.build) or r['rating']) if r else None

    def value(self, it):
        """(value, how)"""
        v, r, s = ep(it, self.w), self.rate(it['id']), it['slot']
        if self.sims and self.base.get(s):
            if it['id'] in self.sims:
                return self.base[s] + self.sims[it['id']], 'sim'
            if it['id'] in self.g['baseline'] and self.is_base(it['id']):
                return self.base[s], 'sim'
            if r in SIM_BEHIND and self.sim_top.get(s):
                # Rated but not listed with a gain: the guide defines each rating as a distance behind the best item
                # (or behind the best "Great" one, in slots where the best is far ahead).
                best, great = self.sim_top[s]
                ref = great if great is not None and best - great > 6 else best
                return self.base[s] + ref - SIM_BEHIND[r], 'sim rating'
        if r and s:
            g = self.anchor.get(s, 0) * RATING[r]
            return (.5 * v + .5 * g if v > .25 * g else g), 'rating'
        return v, 'stats'


def _with_armory_stats(it, g):
    """Random-suffix gear ('... of Shadow Wrath'): Wowhead's base item lacks the suffix, the armory shows it."""
    if g.get('stats') and g.get('name') and g['name'] != it['name']:
        st = dict(it['stats'])
        for k in ('HIT', 'CRIT', 'HASTE'):   # 10 rating = 1%
            if f'{k}_RATING' in g['stats']:
                st[k.lower()] = g['stats'][f'{k}_RATING'] / 10
        for k in _SCHOOLS:
            if f'BONUS_STAT_{k.upper()}_DAMAGE_DONE' in g['stats']:
                st[k] = g['stats'][f'BONUS_STAT_{k.upper()}_DAMAGE_DONE']
        for k, a in (('STAMINA', 'sta'), ('INTELLECT', 'int'), ('SPIRIT', 'spi'), ('STRENGTH', 'str'), ('AGILITY', 'agi'),
                     ('ATTACK_POWER', 'ap'), ('SPELL_POWER', 'sp'), ('SPELL_POWER', 'heal'), ('MANA_REGENERATION', 'mp5')):
            if k in g['stats']:
                st[a] = g['stats'][k]
        return dict(it, stats=st, name=g['name'])
    return it


class Gear:
    """What the character owns, and how much a new item would add."""

    def __init__(self, char, val, spec):
        self.val, self.dw = val, spec in DUAL_WIELD
        self.equipped = {s: _with_armory_stats(item(g['id']), g) for s, g in char['gear'].items()}
        self.owned = list(self.equipped.values()) + [x for x in (item(i) for i in char['bags'])
                                                     if not x['classes'] or char['class'] in x['classes']]
        self.ids = {i['id'] for i in self.owned}
        self.best = {}
        for it in self.owned:
            if it['slot']:
                self.best.setdefault(it['slot'], []).append((val.value(it)[0], it))
        for s in self.best:
            uniq = {}
            for v, it in self.best[s]:
                uniq.setdefault(it['id'], (v, it))
            worn = [it['id'] for it in self.equipped.values()]
            self.best[s] = sorted(uniq.values(), key=lambda x: (-x[0], x[1]['id'] not in worn))

    def top(self, slot, n=0):
        b = self.best.get(slot, [])
        return b[n] if len(b) > n else (0, None)

    def _hands(self, extra=None):
        """Best main hand + off hand (or two-hander) value, and the items used."""
        pool = {s: list(self.best.get(s, [])) for s in ('twohand', 'mainhand', 'onehand', 'offhand')}
        if extra:
            pool[extra[1]['slot']].append(extra)
        two = max(pool['twohand'], key=lambda x: x[0], default=(0, None))
        ones = [(v, it, 'mh') for v, it in pool['mainhand']] + [(v, it, 'any') for v, it in pool['onehand']]
        best = (two[0], [two[1]] if two[1] else [])
        for a in ones or [(0, None, 'mh')]:
            offs = [(v, it) for v, it in pool['offhand']]
            if self.dw:
                w = self.val.w
                offs += [(v - it['stats'].get('dps', 0) * (w.get('mh', 0) - w.get('oh', 0)), it)
                         for v, it, h in ones if h == 'any' and it is not a[1]]
            o = max(offs, key=lambda x: x[0], default=(0, None))
            tot = a[0] + max(o[0], 0)
            if tot > best[0]:
                best = (tot, [x for x in (a[1], o[1]) if x])
        return best

    def upgrade(self, it):
        """(gain, [items it replaces], note)"""
        v, how = self.val.value(it)
        s = it['slot']
        if s in ('twohand', 'mainhand', 'onehand', 'offhand'):
            old, used = self._hands()
            new, use2 = self._hands((v, it))
            note = ''
            if it in use2 and s in ('mainhand', 'onehand') and len(use2) == 1:
                note = 'you have no off-hand to pair with it'
            if it not in use2 and s == 'offhand':
                note = 'needs a main hand better than your current weapon setup'
            return new - old, [x for x in used if x not in use2] or used, note
        n = 1 if s in ('finger', 'trinket') else 0
        cv, cur = self.top(s, n)
        return v - cv, [cur] if cur else [], ''


def win_odds(others, mine, open_rollers):
    """(P win if I reserve it `mine` times, P win if I don't)."""
    if mine:
        return mine / (mine + others)
    return 0.0 if others else 1 / (1 + open_rollers)


def plan(char, history=None, spec=None, build=None, raid='barrow', kills=None, srs=2, allow_dup=False,
         open_rollers=3, sr_text=''):
    if raid not in RAIDS:
        raise ValueError('Unknown raid')
    notes = []
    if spec not in SPECS or spec.split('-')[0] != char['class']:
        spec = char['spec']
        if not spec:
            spec = next(k for k in SPECS if k.split('-')[0] == char['class'])
            notes.append(f"Couldn't tell {char['name']}'s spec from their talents, so this assumes {SPECS[spec][0]}. Change it above if that's wrong.")
    srs = min(max(int(srs or 1), 1), 5)
    open_rollers = max(float(open_rollers or 0), 0)
    R = RAIDS[raid]
    kill = default_kill_chances(raid, history or {})
    for b, p in (kills or {}).items():
        if b in kill:
            kill[b] = min(max(float(p), 0), 1)
    kill[TRASH] = 1.0 if any(kill.values()) else 0.0

    guide = parse_bis(W.guide_markup(f"classes/{char['class']}/{SPECS[spec][2]}"))
    if not guide['ranks']:
        raise W.WebError("Couldn't find any ranked items in Wowhead's guide (its layout may have changed)")
    if guide['builds'] and build not in guide['builds']:
        build = guide['builds'][0]
    build = build if guide['builds'] else None
    w = spec_weights(spec, build)
    loot = loot_table()
    W.prefetch(list(guide['ranks']) + [g['id'] for g in char['gear'].values()] + list(char['bags']))
    val = Valuer(guide, w, build)
    gear = Gear(char, val, spec)

    vague = [g['name'] for s, g in char['gear'].items() if g['name'] and 'stats' not in g and g['name'] != item(g['id'])['name']]
    if vague:
        notes.append('The addon data has no stats for random-suffix gear (' + ', '.join(vague) + '), so it counts as weaker than it is. '
                     "Loading this character by armory link gives exact stats.")

    # The current SR list, keyed by the item that actually drops (tier pieces -> their token).
    if re.match(r'\s*(https?://)?(www\.|legacy\.)?softres\.it/\S+\s*$', sr_text or ''):
        sr_text = W.softres_csv(sr_text)
    rows, warn = parse_sr(sr_text)
    strangers = {i for _, i, _ in rows if i and i not in loot and i not in val.ranked}
    if len(rows) > MAX_SR_ROWS or len(strangers) > MAX_SR_STRANGERS:
        raise ValueError('That SR list is too long, or is for a different raid')
    notes += warn
    by_name = {_norm(it['name']): i for i, it in val.ranked.items()}
    need_names = any(i is None for _, i, _ in rows)
    if need_names:
        ids = [i for i, (rk, _) in loot.items() if rk == raid]
        W.prefetch(ids)
        by_name.update({_norm(item(i)['name']): i for i in ids})
    reserves, unknown, mine_existing, players = {}, [], [], set()
    for who, iid, name in rows:
        iid = iid or by_name.get(_norm(name))
        if not iid:
            unknown.append(name)
            continue
        iid = token_for(item(iid)) or iid
        if _same_player(who, char['name']):
            mine_existing.append(iid)
            continue
        players.add(who.lower())
        reserves.setdefault(iid, []).append(who)
    if not rows:
        notes.append('No SR list loaded, so win chances assume nobody else reserves these items.')
    if unknown:
        notes.append("Didn't recognise these reserved items: " + ', '.join(sorted(set(unknown))[:6]))
    if rows and len(players) < R['size'] - 1:
        notes.append(f"The SR list covers {len(players)} other raider{'' if len(players) == 1 else 's'} of {R['size'] - 1}. "
                     'Odds will drop if more people reserve the same items.')
    if mine_existing:
        notes.append(f"{char['name']} already has {len(mine_existing)} reserve(s) on that list; they aren't counted as competition.")

    # Candidates: everything Wowhead's guide ranks for the spec that drops in this raid.
    cands, unplaced, owned = [], [], []
    pool = dict(val.ranked)
    if sum(i in loot or token_for(it) is not None for i, it in pool.items()) < 5:
        ids = [i for i, (rk, _) in loot.items() if rk == raid and i not in TOKEN_IDS]
        W.prefetch(ids)
        pool.update({i: item(i) for i in ids if i not in pool and usable(item(i), char['class'])})
        notes.append(f"Wowhead's {SPECS[spec][0]} guide doesn't rate raid drops yet, so these are scored on stats alone "
                     '(tier tokens, procs and set bonuses are missing). Treat the ranking as a rough guide.')
    for iid, it in pool.items():
        if not it['slot'] or (it['classes'] and char['class'] not in it['classes']):
            continue
        tok = token_for(it)
        drop_id = tok or iid
        if drop_id not in loot:
            if iid in guide['pending']:
                unplaced.append(it['name'])
            continue
        rk, boss = loot[drop_id]
        if rk != raid:
            continue
        if iid in gear.ids:
            owned.append(it['name'])
            continue
        gain, repl, note = gear.upgrade(it)
        d = item(drop_id)
        dc = d['dropChance'] or it['dropChance']
        guess = dc is None
        dc = dc if dc is not None else (TOKEN_DROP if tok else TRASH_DROP if boss == TRASH else DEFAULT_DROP)
        others = reserves.get(drop_id, [])
        blind = [x['name'] for x in repl if x['unvalued'] and val.value(x)[1] == 'stats']
        if blind and gain > 0:
            note = '; '.join(filter(None, [note, f"{blind[0]} has an effect that isn't counted, so the real gain is smaller"]))
        how = val.value(it)[1]
        p_kill = kill.get(boss, 0.5)
        win, free = win_odds(len(others), 1, open_rollers), win_odds(len(others), 0, open_rollers)
        cands.append({'id': iid, 'dropId': drop_id, 'item': it['name'], 'token': d['name'] if tok else None,
                      'quality': it['quality'], 'slot': it['slot'], 'boss': boss, 'rating': val.rate(iid), 'how': how,
                      'gain': round(gain, 1), 'replaces': ' + '.join(x['name'] for x in repl) or 'empty slot',
                      'kill': p_kill, 'drop': dc, 'dropGuess': guess, 'competitors': others, 'win': win, 'open': free,
                      'chance': p_kill * dc * win, 'value': round(p_kill * dc * gain * (win - free), 3) if gain > 0 else 0,
                      'note': note, 'unvalued': it['unvalued'], 'sim': val.sims.get(iid)})
    # Two sets can share a token (e.g. Holy and Shadow priest): one reserve covers both, so keep the better piece.
    best = {}
    for c in cands:
        if c['dropId'] not in best or c['gain'] > best[c['dropId']]['gain']:
            best[c['dropId']] = c
    cands = list(best.values())
    if unplaced:
        notes.append("Wowhead rates these raid drops but doesn't say which boss has them yet: " + ', '.join(unplaced))
    cands.sort(key=lambda c: (-c['value'], -c['gain']))
    picks = choose(cands, srs, allow_dup, open_rollers)
    out = {
        'character': {k: char.get(k) for k in ('name', 'class', 'guild', 'level', 'updated', 'source', 'url')},
        'spec': spec, 'specLabel': SPECS[spec][0], 'build': build, 'builds': guide['builds'], 'unit': w['unit'],
        'raid': raid, 'raidName': R['name'], 'kills': {b: kill[b] for b in R['bosses']}, 'picks': picks, 'items': cands,
        'owned': owned, 'notes': notes, 'reserveCount': len(rows), 'players': len(players),
        'guideUrl': W.GUIDE + f"classes/{char['class']}/{SPECS[spec][2]}",
        'gear': [{'slot': s, 'item': it['name'], 'id': it['id'], 'quality': it['quality'],
                  'value': round(val.value(it)[0], 1), 'rating': val.rate(it['id'])} for s, it in gear.equipped.items()],
    }
    if picks:
        # Items that would have made the cut if their boss were a sure kill and nobody else wanted them.
        ideal = lambda c: c['drop'] * c['gain'] * (1 - win_odds(0, 0, open_rollers))
        skipped = [c for c in cands if ideal(c) > min(p['value'] for p in picks) and c['id'] not in {p['id'] for p in picks}]
        out['skipped'] = [{'item': c['item'], 'why': _why_not(c)} for c in sorted(skipped, key=lambda c: -ideal(c))[:4]]
    return out


def _why_not(c):
    bits = []
    if c['kill'] < .5:
        bits.append(f"{c['boss']} is only {c['kill']:.0%} likely to die" if c['kill'] else f"you don't expect to kill {c['boss']}")
    if c['competitors']:
        n = len(c['competitors'])
        bits.append(f"{n} other{'s have' if n > 1 else ' has'} it reserved")
    if c['drop'] < .08:
        bits.append(f"it only drops {c['drop']:.0%} of the time")
    return '; '.join(bits) or 'the picks give a better overall return'


def _group(c):
    return 'weapon' if c['slot'] in ('twohand', 'mainhand', 'onehand') else c['slot']


def _expected(cands, counts, open_rollers):
    """Expected gain over the whole raid when `counts` {index: reserves} are used. Items for one slot don't stack:
    you wear the best one you win."""
    total, groups = 0.0, {}
    for i, c in enumerate(cands):
        groups.setdefault(_group(c), []).append((c['gain'], i))
    for g in groups.values():
        miss = 1.0
        for gain, i in sorted(g, reverse=True):
            c = cands[i]
            p = c['kill'] * c['drop'] * win_odds(len(c['competitors']), counts.get(i, 0), open_rollers)
            total += miss * p * gain
            miss *= 1 - p
    return total


def choose(cands, srs, allow_dup, open_rollers):
    """The set of reserves with the highest expected gain."""
    pool = [c for c in cands if c['value'] > 0][:14 if srs <= 3 else 10]
    if not pool:
        return []
    base = _expected(pool, {}, open_rollers)
    n = srs if allow_dup else min(srs, len(pool))
    combos = (itertools.combinations_with_replacement if allow_dup else itertools.combinations)(range(len(pool)), n)
    best, best_v = (), -1
    for combo in combos:
        counts = {i: combo.count(i) for i in combo}
        v = _expected(pool, counts, open_rollers)
        if v > best_v + 1e-9:
            best, best_v = counts, v
    out = []
    for i, k in best.items():
        c = pool[i]
        win = win_odds(len(c['competitors']), k, open_rollers)
        without = {j: x for j, x in best.items() if j != i}
        out.append(dict(c, reserves=k, win=win, chance=c['kill'] * c['drop'] * win,
                        value=round(best_v - _expected(pool, without, open_rollers), 2)))
    out.sort(key=lambda c: -c['value'])
    if out:
        out[0]['setValue'] = round(best_v - base, 2)
    return out

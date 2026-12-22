"""Offline checks for the soft-reserve planner:  python3 -m unittest discover -s tests"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srsite import srplan as S, webdata as W  # noqa: E402


def cand(i, gain, kill=1.0, drop=.2, others=0, slot='head'):
    win, free = S.win_odds(others, 1, 3), S.win_odds(others, 0, 3)
    return {'id': i, 'item': str(i), 'gain': gain, 'kill': kill, 'drop': drop, 'competitors': ['x'] * others, 'slot': slot,
            'value': kill * drop * gain * (win - free)}


def picks(c, n=1, dup=False):
    return [p['id'] for p in S.choose(sorted(c, key=lambda x: -x['value']), n, dup, 3)]


class Odds(unittest.TestCase):
    def test_win(self):
        self.assertEqual(S.win_odds(3, 1, 9), .25)
        self.assertEqual(S.win_odds(1, 2, 9), 2 / 3)
        self.assertEqual(S.win_odds(1, 0, 3), 0)      # reserved by someone else: can't roll
        self.assertEqual(S.win_odds(0, 0, 3), .25)

    def test_unlikely_boss_loses(self):
        self.assertEqual(picks([cand('end', 40, kill=.1), cand('early', 15, kill=.95)]), ['early'])
        self.assertEqual(picks([cand('end', 40, kill=.95), cand('early', 15, kill=.95)]), ['end'])

    def test_competition_loses(self):
        self.assertEqual(picks([cand('hot', 30, others=5), cand('quiet', 20)]), ['quiet'])

    def test_same_slot_does_not_stack(self):
        c = [cand('a', 30, drop=.9), cand('b', 29, drop=.9), cand('c', 20, drop=.9, slot='feet')]
        self.assertEqual(set(picks(c, 2)), {'a', 'c'})

    def test_stacking(self):
        c = [cand('a', 50, others=4), cand('b', 1, slot='feet')]
        self.assertEqual(S.choose(c, 2, True, 3)[0]['reserves'], 2)
        self.assertEqual(picks([cand('a', -5)]), [])


class SrList(unittest.TestCase):
    def test_softres_csv(self):
        rows, warn = S.parse_sr('Item,ItemId,From,Name,Class,Spec,Note,Date\n"Hat, of X",123,Boss,Ann Bee,Mage,Fire,"hi, there",2026-12-20\n')
        self.assertEqual((rows, warn), ([('Ann Bee', 123, 'Hat, of X')], []))

    def test_lines(self):
        rows, warn = S.parse_sr('Ann Bee - Soulrip Staff\nCy: 278229\nnonsense')
        self.assertEqual(rows, [('Ann Bee', None, 'Soulrip Staff'), ('Cy', 278229, '278229')])
        self.assertEqual(len(warn), 1)

    def test_names(self):
        self.assertTrue(S._same_player('ann', 'Ann Bee'))
        self.assertTrue(S._same_player('Ann-Bee', 'Ann Bee'))
        self.assertFalse(S._same_player('Ann Cee', 'Ann Bee'))


class Weapons(unittest.TestCase):
    def gain(self, staff_rating):
        def it(i, slot, sp):
            return {'id': i, 'name': str(i), 'slot': slot, 'stats': {'sp': sp}, 'classes': []}
        items = {1: it(1, 'twohand', 98), 2: it(2, 'mainhand', 94), 3: it(3, 'offhand', 18)}
        guide = {'ranks': {1: {'rating': staff_rating}, 2: {'rating': 'Good'}, 3: {'rating': 'Good'}}, 'sims': {}, 'baseline': {}, 'builds': []}
        with mock.patch.object(S, 'item', items.get):
            val = S.Valuer(guide, {'unit': 'spell power', 'sp': 1}, None)
            gear = S.Gear({'class': 'mage', 'bags': set(), 'gear': {'mainhand': {'id': 2, 'name': '2'}, 'offhand': {'id': 3, 'name': '3'}}}, val, 'mage-fire')
            return gear.upgrade(items[1])[0]

    def test_best_staff_beats_lesser_pair(self):
        self.assertGreater(self.gain('BiS'), 0)         # even though the pair has more spell power
        self.assertLessEqual(self.gain('Good'), 0)


class Parsing(unittest.TestCase):
    def test_rating(self):
        for t, r in {'BiS Raid BiS (set)': 'BiS', 'BIS': 'BiS', 'BiS vs Undead': 'Situational', 'BiS (Orc)': 'Situational',
                     'Pre-BiS': 'Pre-raid BiS', 'Near BiS - Hyjal': 'Great', 'Almost BiS': 'Great', 'Pre-BiS/Almost BiS': 'Pre-raid BiS', 'Defensive BiS': 'BiS',
                     'Offensive BIS': 'Great', 'Offensive Good': 'Good', 'Fine (Great Beasts)': 'Optional', 'Against Undead': 'Situational', 'Okay Hit': 'Optional', 'Head': None, '': None}.items():
            self.assertEqual(S.rating(t), r, t)

    def test_tooltip(self):
        t = ('<!--ilvl-->70<table width="100%"><tr><td>Head</td><th></th></tr></table><span><!--stat7-->+21 Stamina</span><br>'
             '<span class="q2">Equip: Improves your chance to hit by 1.1%.</span><br><span class="q2">Equip: Increases damage and healing '
             'done by magical spells and effects by up to <span><!--rtg41-->22</span>.</span><br><span>Equip: Increases damage done to Undead '
             'by magical spells and effects by up to 26.</span><br><a href="/forever/item-set=1/x">x</a><br><span>(2) Set : '
             'Improves your chance to hit by 1.0%.</span><div>Drop Chance: 11.05%</div>')
        it = S.parse_tooltip(1, {'name': 'x', 'quality': 4, 'tooltip': t})
        self.assertEqual(it['stats'], {'sta': 21, 'hit': 1.1, 'sp': 22, 'heal': 22})
        self.assertEqual((it['slot'], it['ilvl'], it['dropChance'], len(it['unvalued'])), ('head', 70, .1105, 1))

    def test_roster(self):
        c = {'name': 'Ann', 'surname': 'Bee', 'level': 60, 'class': {'slug': 'mage'}}
        d = {'data': {'Guild': {'roster': [{'character': {**c, 'name': 'Zed', 'class': None}}, {'character': c}]}}}
        self.assertEqual(W.parse_roster(d), [{'name': 'Ann Bee', 'class': 'mage', 'level': 60}, {'name': 'Zed Bee', 'class': '', 'level': 60}])
        for bad in ({'data': {'Guild': None}}, {'data': {'Guild': {'roster': []}}}, {}):
            self.assertRaises(W.WebError, W.parse_roster, bad)

    def test_armory_links(self):
        self.assertEqual(W.armory_ref('https://worldofwarcraft.blizzard.com/en-gb/forever/eu/armory/character/ann-bee/?x=1'), ('eu', 'ann-bee'))
        self.assertEqual(W.armory_ref('Ann Beë'), ('us', 'ann-beë'))
        for bad in ('Ann', 'http://evil.example/../x', ''):
            self.assertRaises(W.WebError, W.armory_ref, bad)


if __name__ == '__main__':
    unittest.main()

"""Offline checks for the web server."""
import http.client
import json
import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srsite import server as V, srplan as P, webdata as W  # noqa: E402


class Args(unittest.TestCase):
    def test_defaults_and_clamping(self):
        who, a = V.plan_args({'armory': ' Ann Bee ', 'raid': 'hyjal', 'kills': {'Bandalar': 250}, 'srs': 99})
        self.assertEqual((who, a['kills'], a['srs'], a['open_rollers']), ('Ann Bee', {'Bandalar': 1.0}, 5, 3))

    def test_rejects(self):
        for bad in ([], {}, {'armory': 5}, {'armory': 'a b', 'raid': 'x'}, {'armory': 'a b', 'srs': float('nan')},
                    {'armory': 'a b', 'kills': [1]}, {'armory': 'a b', 'kills': {'x': 'y'}}, {'armory': 'a' * 999}):
            self.assertRaises(V.BadRequest, V.plan_args, bad)

    def test_limiter(self):
        lim = V.Limiter(2)
        self.assertEqual([lim.ok('a', 0), lim.ok('a', 1), lim.ok('a', 2), lim.ok('b', 2), lim.ok('a', 61)], [True, True, False, True, True])


class Guild(unittest.TestCase):
    def test_guild_file(self):          # also stops Render deploying a broken guild.json
        g = V.load_guild()
        self.assertTrue(g['guild'] and g['members'])

    def test_falls_back_to_saved_members(self):
        with mock.patch.object(W, 'guild_roster', side_effect=W.WebError('down')) as live, mock.patch('builtins.print'), \
                mock.patch.object(V, '_roster_retry', 0.0):
            self.assertEqual(V.members({'guild': 'X', 'members': [1]}), [1])
            self.assertEqual(V.members({'guild': 'X'}), [])
            self.assertEqual(live.call_count, 1)        # doesn't hammer the armory while it's down


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = V.Server(('127.0.0.1', 0), V.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.srv.server_address[1], timeout=5)
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_pages(self):
        p = mock.patch.object(W, 'guild_roster', return_value=[{'name': 'Ann Bee', 'level': 60}, {'name': 'Alt Bee', 'level': 59}])
        p.start()
        self.addCleanup(p.stop)
        for path in ('/', '/app.js', '/style.css', '/healthz', '/api/meta'):
            r, data = self.req('GET', path)
            self.assertEqual(r.status, 200, path)
            self.assertTrue(data)
            self.assertIn("script-src 'self'", r.getheader('Content-Security-Policy'))
        self.assertEqual([m['name'] for m in json.loads(self.req('GET', '/api/meta')[1])['members']], ['Ann Bee'])
        for path in ('/../server.py', '/server.py', '/static/app.js', '/api/plan'):
            self.assertEqual(self.req('GET', path)[0].status, 404, path)

    def test_errors_are_json(self):
        self.assertEqual(self.req('POST', '/api/plan', b'{nope')[0].status, 400)
        self.assertEqual(self.req('POST', '/api/plan', b'', {'Content-Length': str(V.MAX_BODY + 1)})[0].status, 413)
        with mock.patch.object(P, 'armory_character', side_effect=W.WebError('no such character')):
            r, data = self.req('POST', '/api/plan', json.dumps({'armory': 'Ann Bee'}))
            self.assertEqual((r.status, json.loads(data)['error']), (400, 'no such character'))
        with mock.patch.object(P, 'armory_character', side_effect=KeyError('secret')), mock.patch('traceback.print_exc'):
            r, data = self.req('POST', '/api/plan', json.dumps({'armory': 'Ann Bee'}))
            self.assertEqual(r.status, 500)
            self.assertNotIn(b'secret', data)


if __name__ == '__main__':
    unittest.main()

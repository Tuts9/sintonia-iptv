import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import mock_server
from sintonia import api
from sintonia.store import Accounts, Store

M3U = '''#EXTM3U url-tvg="http://x/epg.xml"
#EXTINF:-1 tvg-id="g1" tvg-logo="http://x/a.png" group-title="Notícias, 24h",Canal, Um
http://h/live/u/p/1.ts
#EXTINF:-1 group-title="Filmes",Filme A (2020)
http://h/movie/u/p/2.mp4
#EXTINF:-1 group-title="Séries",Minha Série S01E02
http://h/series/u/p/4.mkv
#EXTINF:-1 group-title="Séries",Minha Série S01 E01
http://h/series/u/p/3.mkv
#EXTINF:-1,Malicioso
file:///etc/passwd
'''


class Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mock_server.serve()
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def account(self, password="teste"):
        return {"id": "a", **api.normalize_login(self.base, "u", password)}

    def test_login_detection(self):
        got = api.normalize_login("http://s:80/get.php?username=u&password=p&type=m3u_plus", "", "")
        self.assertEqual(got, {"type": "xtream", "server": "http://s:80", "username": "u", "password": "p"})
        self.assertEqual(api.normalize_login("http://s/lista.m3u", "", "")["type"], "m3u")
        for path in ("/home/u/l.m3u", r"C:\Users\u\l.m3u"):
            self.assertEqual(api.normalize_login(path, "", ""), {"type": "m3u", "url": path})
        self.assertEqual(api.normalize_login("s:8080/", "u", "p")["server"], "http://s:8080")

    def test_wrong_password_and_offline(self):
        with self.assertRaisesRegex(api.ProviderError, "incorretos"):
            api.Xtream(self.account("x")).login()
        with self.assertRaises(api.ProviderError) as e:
            api.Xtream({**self.account(), "server": "http://127.0.0.1:1"}).login()
        self.assertNotIn("teste", str(e.exception))

    def test_m3u(self):
        sections, episodes, epg = api.parse_m3u(M3U)
        live = sections["live"][1]
        self.assertEqual([(i["name"], i["cat"]) for i in live], [("Canal, Um", "Notícias, 24h")])
        self.assertEqual(len(sections["movie"][1]), 1)
        self.assertEqual([i["name"] for i in sections["series"][1]], ["Minha Série"])
        self.assertEqual(len(episodes), 2)
        self.assertEqual(epg, "http://x/epg.xml")
        with self.assertRaises(api.ProviderError):
            api.parse_m3u("<html>erro</html>")

    def test_sync_search_and_state(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            store, acc = Store(d), self.account()
            self.addCleanup(store.db.close)
            self.assertEqual(store.sync(acc), [])
            self.assertEqual(len(store.items("a", ["movie"])), 60000)
            t = time.time()
            self.assertEqual(len(store.items("a", ["movie"], search="coracao 59999")), 1)
            self.assertLess(time.time() - t, 0.5)
            self.assertEqual(store.items("a", ["movie"], search="100%"), [])
            store.set_favorite("a", "live", "5", True)
            store.sync(acc)
            self.assertEqual([i["id"] for i in store.items("a", ["live"], owner="a")], ["5"])
            for eid in ("101", "102"):
                store.save_progress("a", {"kind": "episode", "id": eid, "name": "E", "parent": "1"}, 100, 1000)
            store.save_progress("a", {"kind": "movie", "id": "9", "name": "visto"}, 990, 1000)
            self.assertEqual([r["id"] for r in store.recent("a", False)], ["102"])

    def test_profiles_gates_and_suggestions(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            store, acc = Store(d), self.account()
            self.addCleanup(store.db.close)
            store.sync(acc)
            store.classify("a")
            adult = {i["id"] for i in store.items("a", ["movie"], cat="4")}
            kids = {i["id"] for i in store.items("a", ["movie"], cat="5")}
            self.assertTrue(adult and kids)
            # Favoritos e progresso não vazam entre perfis.
            store.set_favorite("a/p2", "movie", "1", True)
            self.assertEqual(store.items("a", ["movie"], owner="a"), [])
            self.assertEqual(len(store.items("a", ["movie"], owner="a/p2")), 1)
            # Sugestões nunca trazem adulto, mesmo desbloqueado.
            for rows in (store.picks("a", "a", "movie", limit=60000), store.highlights("a", "a", "movie", 60000)):
                self.assertTrue(rows)
                self.assertFalse(adult & {i["id"] for i in rows})
            some = store.picks("a", "a", "movie", limit=1)[0]
            store.rate("a", "movie", some["id"], -1)
            self.assertNotEqual(store.picks("a", "a", "movie", limit=1)[0]["id"], some["id"])
            # Bloqueio adulto vale para lista, busca, categorias e histórico.
            store.save_progress("a", {"kind": "movie", "id": min(adult), "name": "x"}, 100, 1000)
            self.assertEqual(len(store.recent("a", False)), 1)
            store.hide_adult = True
            self.assertFalse(adult & {i["id"] for i in store.items("a", ["movie"], search="coracao")})
            self.assertNotIn("4", [c["id"] for c in store.categories("a", "movie")])
            self.assertEqual(store.recent("a", False), [])
            store.kids_only = True
            self.assertEqual({i["id"] for i in store.items("a", ["movie"])}, kids)
            self.assertEqual([c["id"] for c in store.categories("a", "movie")], ["5"])
            store.kids_only = store.hide_adult = False
            store.save_progress("a", {"kind": "episode", "id": "101", "name": "E", "parent": "3"}, 100, 1000)
            self.assertEqual(store.seeds("a", "a")[0]["id"], "3")
            store.write("UPDATE progress SET updated=5 WHERE kind='episode'")
            self.assertEqual([s["id"] for s in store.renewed_series("a", "a")], ["3"])
            store.forget_account("a")
            self.assertEqual(store.favorites("a/p2"), set())

    def test_failed_sync_keeps_cache(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            store = Store(d)
            self.addCleanup(store.db.close)
            store.sync(self.account())
            with self.assertRaises(api.ProviderError):
                store.sync({**self.account(), "server": "http://127.0.0.1:1"})
            self.assertEqual(len(store.items("a", ["live"])), 2000)

    def test_epg_and_catchup(self):
        x = api.Xtream(self.account())
        guide = x.epg("1")
        self.assertEqual(guide[0]["title"], "Programa -3")
        self.assertRegex(x.catchup_url("1", guide[0]), r"/timeshift/u/teste/60/\d{4}-\d\d-\d\d:\d\d-\d\d/1\.ts$")
        _, episodes = x.series_info("1")
        self.assertEqual(len(episodes), 10)

    def test_xmltv_time(self):
        self.assertEqual(api.xmltv_time("20240101030000 -0300"), api.xmltv_time("20240101060000 +0000"))

    def test_accounts_file_is_private(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            Accounts(d, keyring=False).add(self.account())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(f"{d}/contas.json").st_mode), 0o600)
            else:
                self.assertNotIn(b"teste", Path(d, "contas.json").read_bytes())
            self.assertEqual(Accounts(d, keyring=False).current["username"], "u")


if __name__ == "__main__":
    unittest.main()

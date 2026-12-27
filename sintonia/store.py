"""Contas, catálogo em cache, favoritos e progresso."""
import json
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import uuid
from pathlib import Path

from . import APP_ID, api

if sys.platform == "win32":
    from . import dpapi
else:
    dpapi = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS cats(account, kind, id, name, pos, PRIMARY KEY(account, kind, id));
CREATE TABLE IF NOT EXISTS items(account, kind, id, name, norm, cat, logo, pos, rating, ext, url,
  archive, added, epg_id, parent, season, episode, PRIMARY KEY(account, kind, id));
CREATE INDEX IF NOT EXISTS items_cat ON items(account, kind, cat, pos);
CREATE INDEX IF NOT EXISTS items_parent ON items(account, kind, parent);
CREATE TABLE IF NOT EXISTS favs(account, kind, id, added, PRIMARY KEY(account, kind, id));
CREATE TABLE IF NOT EXISTS progress(account, kind, id, position, duration, updated, payload,
  PRIMARY KEY(account, kind, id));
CREATE TABLE IF NOT EXISTS ratings(account, kind, id, value, PRIMARY KEY(account, kind, id));
CREATE TEMP TABLE IF NOT EXISTS adult(account, kind, cat, PRIMARY KEY(account, kind, cat));
CREATE TEMP TABLE IF NOT EXISTS kids(account, kind, cat, PRIMARY KEY(account, kind, cat));
CREATE TABLE IF NOT EXISTS epg(account, channel, start, stop, title, descr);
CREATE INDEX IF NOT EXISTS epg_ch ON epg(account, channel, start);
"""
ORDERS = {"default": "i.pos", "name": "i.norm", "recent": "i.added DESC, i.pos",
          "rating": "i.rating DESC, i.pos"}
WATCHED = 0.95
# Provedores não informam classificação etária; o nome da categoria é a única pista disponível.
ADULT_RE = re.compile(r"adult|xxx|\+ ?18|18 ?\+|porn|erotic|sexy|\bhot\b")
KIDS_RE = re.compile(r"infantil|infantis|kids|crianc|desenho|cartoon|animac|familia|disney junior|\bbaby\b")


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        # Listas M3U trazem a senha dentro de cada URL, então a pasta é só do usuário.
        os.chmod(self.folder, 0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.folder / "catalogo.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.classified = None
        self.kids_only = False
        self.hide_adult = False

    def classify(self, account):
        """Separa as categorias adultas e infantis pelo nome. Refazer após cada atualização."""
        self.classified = account
        adult, kids = [], []
        for r in self.rows("SELECT kind, id, name FROM cats WHERE account=?", (account,)):
            name = fold(r["name"])
            if ADULT_RE.search(name):
                adult.append((account, r["kind"], r["id"]))
            elif KIDS_RE.search(name):
                kids.append((account, r["kind"], r["id"]))
        with self.lock, self.db:
            for table, found in (("adult", adult), ("kids", kids)):
                self.db.execute(f"DELETE FROM {table}")
                self.db.executemany(f"INSERT INTO {table} VALUES(?,?,?)", found)

    def gate(self, safe=False):
        """Trecho SQL que aplica perfil infantil e bloqueio adulto à tabela 'i'."""
        same = "g.account=i.account AND g.kind=i.kind AND g.cat=i.cat"
        if self.kids_only:
            return f" AND EXISTS(SELECT 1 FROM kids g WHERE {same})"
        if self.hide_adult or safe:
            return f" AND NOT EXISTS(SELECT 1 FROM adult g WHERE {same})"
        return ""

    def rows(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def write(self, sql, args=()):
        with self.lock, self.db:
            self.db.execute(sql, args)

    # Catálogo
    def replace(self, account, kind, cats, items):
        rows = [(account, kind, i["id"], i["name"], fold(i["name"]), i["cat"], i.get("logo", ""), n,
                 i.get("rating", 0), i.get("ext", ""), i.get("url", ""), i.get("archive", 0),
                 i.get("added", 0), i.get("epg_id", ""), i.get("parent", ""), i.get("season", 0),
                 i.get("episode", 0)) for n, i in enumerate(items)]
        with self.lock, self.db:
            self.db.execute("DELETE FROM cats WHERE account=? AND kind=?", (account, kind))
            self.db.execute("DELETE FROM items WHERE account=? AND kind=?", (account, kind))
            self.db.executemany("INSERT OR IGNORE INTO cats VALUES(?,?,?,?,?)",
                                [(account, kind, c, n, p) for p, (c, n) in enumerate(cats)])
            self.db.executemany(f"INSERT OR IGNORE INTO items VALUES({','.join('?' * 17)})", rows)

    def sync(self, account, progress=lambda text: None):
        """Atualiza o catálogo. Se uma parte falhar, o cache anterior dela continua valendo."""
        aid, errors = account["id"], []
        if account["type"] == "m3u":
            progress("Baixando lista…")
            sections, episodes, epg_url = api.load_m3u(account)
            for kind, (cats, items) in sections.items():
                self.replace(aid, kind, cats, items)
            self.replace(aid, "episode", [], episodes)
            if epg_url:
                progress("Baixando guia de programação…")
                try:
                    self.sync_epg(account, epg_url)
                except api.ProviderError as e:
                    errors.append(f"Guia: {e}")
            return errors
        client = api.Xtream(account)
        for kind, label in (("live", "canais"), ("movie", "filmes"), ("series", "séries")):
            progress(f"Baixando {label}…")
            try:
                self.replace(aid, kind, *client.catalog(kind))
            except api.ProviderError as e:
                errors.append(f"{label.capitalize()}: {e}")
        if len(errors) == 3:
            raise api.ProviderError(errors[0])
        return errors

    def sync_epg(self, account, url):
        aid, now = account["id"], int(time.time())
        channels = {r[0] for r in self.rows(
            "SELECT DISTINCT epg_id FROM items WHERE account=? AND kind='live' AND epg_id<>''", (aid,))}
        rows = [(aid, *p) for p in api.load_xmltv(url, channels, now - 86400, now + 3 * 86400,
                                                  account.get("user_agent"))]
        with self.lock, self.db:
            self.db.execute("DELETE FROM epg WHERE account=?", (aid,))
            self.db.executemany("INSERT INTO epg VALUES(?,?,?,?,?,?)", rows)

    def epg(self, account, channel):
        return [{"start": r["start"], "stop": r["stop"], "title": r["title"], "desc": r["descr"],
                 "local": "", "archive": False} for r in self.rows(
            "SELECT * FROM epg WHERE account=? AND channel=? ORDER BY start", (account, channel))]

    def categories(self, account, kind):
        gate = self.gate().replace("i.cat", "i.id")
        return self.rows(f"SELECT id, name FROM cats i WHERE account=? AND kind=?{gate} ORDER BY pos", (account, kind))

    def has_items(self, account):
        return bool(self.rows("SELECT 1 FROM items WHERE account=? LIMIT 1", (account,)))

    def items(self, account, kinds, cat=None, search="", owner=None, order="default"):
        """Com owner (um perfil), devolve só os favoritos dele."""
        join = "JOIN favs f ON f.account=? AND f.kind=i.kind AND f.id=i.id" if owner else ""
        sql = f"SELECT i.* FROM items i {join} WHERE i.account=? AND i.kind IN ({','.join('?' * len(kinds))})"
        sql += self.gate()
        args = [*([owner] if owner else []), account, *kinds]
        if cat is not None:
            sql, args = sql + " AND i.cat=?", args + [cat]
        for word in fold(search).split():
            word = word.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
            sql, args = sql + r" AND i.norm LIKE ? ESCAPE '\'", args + [f"%{word}%"]
        return [dict(r) for r in self.rows(f"{sql} ORDER BY {ORDERS[order]}", args)]

    def picks(self, account, owner, kind, where="1", args=(), order="i.added DESC", limit=30, unseen=True):
        """Sugestões: nunca trazem conteúdo adulto nem títulos marcados com "não gostei"."""
        seen = "" if not unseen else (" AND NOT EXISTS(SELECT 1 FROM progress p WHERE p.account=? AND p.id=i.id "
                                      "AND p.kind=i.kind)")
        return [dict(r) for r in self.rows(
            f"SELECT i.* FROM items i WHERE i.account=? AND i.kind=? AND i.logo<>''{self.gate(True)}{seen} "
            "AND NOT EXISTS(SELECT 1 FROM ratings r WHERE r.account=? AND r.kind=i.kind AND r.id=i.id AND r.value<0) "
            f"AND {where} ORDER BY {order} LIMIT ?",
            (account, kind, *([owner] if unseen else []), owner, *args, limit))]

    def highlights(self, account, owner, kind, limit=30):
        """Bem avaliados entre os mais novos. Nota 10 redonda costuma ser título com um voto só."""
        return self.picks(account, owner, kind, "i.rating>=6.5 AND i.rating<9.6 AND i.added>=COALESCE((SELECT added "
                          "FROM items WHERE account=? AND kind=? ORDER BY added DESC LIMIT 1 OFFSET 2500),0)",
                          (account, kind), "i.rating DESC, i.added DESC", limit)

    def similar(self, account, owner, item, limit=30):
        return self.picks(account, owner, item["kind"], "i.cat=? AND i.id<>?", (item["cat"], item["id"]),
                          "random()", limit)

    def seeds(self, account, owner, limit=2):
        """Últimos títulos curtidos ou assistidos, um por categoria, para "Porque você assistiu"."""
        rows = self.rows(
            "SELECT kind, id, updated AS at, payload FROM progress WHERE account=? AND kind<>'live' "
            "UNION ALL SELECT kind, id, 9e12, NULL FROM ratings WHERE account=? AND value>0 "
            "ORDER BY at DESC LIMIT 40", (owner, owner))
        out, cats = [], set()
        for r in rows:
            kind, item_id = r["kind"], r["id"]
            if kind == "episode":
                kind, item_id = "series", json.loads(r["payload"]).get("parent")
            found = self.item(account, kind, item_id)
            if found and self.allowed(found, safe=True) and (kind, found["cat"]) not in cats:
                cats.add((kind, found["cat"]))
                out.append(found)
            if len(out) == limit:
                break
        return out

    def renewed_series(self, account, owner):
        """Séries acompanhadas ou favoritas que mudaram desde a última vez que o perfil as viu."""
        last = {}
        for r in self.rows("SELECT updated, payload FROM progress WHERE account=? AND kind='episode'", (owner,)):
            parent = json.loads(r["payload"]).get("parent")
            last[parent] = max(last.get(parent, 0), r["updated"])
        for r in self.rows("SELECT id, added FROM favs WHERE account=? AND kind='series'", (owner,)):
            last.setdefault(r["id"], r["added"])
        found = (self.item(account, "series", i) for i in last if i)
        return sorted((s for s in found if s and s["added"] > last[s["id"]] and self.allowed(s)),
                      key=lambda s: -s["added"])

    def allowed(self, item, safe=False):
        kind, item_id = item["kind"], item["id"]
        if kind == "episode":
            kind, item_id = "series", item.get("parent")
        gate = self.gate(safe)
        return not gate or bool(self.rows(f"SELECT 1 FROM items i WHERE i.account=? AND i.kind=? AND i.id=?{gate}",
                                     (self.classified, kind, item_id)))

    def item(self, account, kind, item_id):
        found = self.rows("SELECT * FROM items WHERE account=? AND kind=? AND id=?", (account, kind, item_id))
        return dict(found[0]) if found else None

    def episodes(self, account, parent):
        return [dict(r) for r in self.rows(
            "SELECT * FROM items WHERE account=? AND kind='episode' AND parent=? ORDER BY season, episode",
            (account, parent))]

    # Favoritos
    def favorites(self, account):
        return {(r["kind"], r["id"]) for r in self.rows("SELECT kind, id FROM favs WHERE account=?", (account,))}

    def set_favorite(self, account, kind, item_id, on):
        if on:
            self.write("INSERT OR IGNORE INTO favs VALUES(?,?,?,?)", (account, kind, item_id, int(time.time())))
        else:
            self.write("DELETE FROM favs WHERE account=? AND kind=? AND id=?", (account, kind, item_id))

    # Gostei / não gostei
    def rating(self, account, kind, item_id):
        r = self.rows("SELECT value FROM ratings WHERE account=? AND kind=? AND id=?", (account, kind, item_id))
        return r[0]["value"] if r else 0

    def rate(self, account, kind, item_id, value):
        self.write("INSERT OR REPLACE INTO ratings VALUES(?,?,?,?)", (account, kind, item_id, value))

    # Progresso
    def watched(self, account):
        return {(r["kind"], r["id"]) for r in self.rows(
            f"SELECT kind, id FROM progress WHERE account=? AND duration>0 AND position>=duration*{WATCHED}", (account,))}

    def last_episode(self, account, series_id):
        for r in self.rows("SELECT id, payload FROM progress WHERE account=? AND kind='episode' ORDER BY updated DESC",
                           (account,)):
            if json.loads(r["payload"]).get("parent") == series_id:
                return r["id"]
        return None

    def clear_progress(self, account, kind, item_id):
        self.write("DELETE FROM progress WHERE account=? AND kind=? AND id=?", (account, kind, item_id))

    def save_progress(self, account, media, position=0, duration=0):
        self.write("INSERT OR REPLACE INTO progress VALUES(?,?,?,?,?,?,?)",
                   (account, media["kind"], media["id"], position, duration, time.time(), json.dumps(media)))

    def progress(self, account, kind, item_id):
        r = self.rows("SELECT position, duration FROM progress WHERE account=? AND kind=? AND id=?",
                      (account, kind, item_id))
        return (r[0]["position"], r[0]["duration"]) if r else (0, 0)

    def recent(self, account, live):
        clause = "kind='live'" if live else f"kind<>'live' AND position>30 AND position<duration*{WATCHED}"
        rows = self.rows(f"SELECT * FROM progress WHERE account=? AND {clause} ORDER BY updated DESC LIMIT 60",
                         (account,))
        out, series = [], set()
        for r in rows:
            media = json.loads(r["payload"])
            if not self.allowed(media):
                continue
            parent = media.get("parent")
            if parent and parent in series:
                continue
            series.add(parent)
            out.append({**media, "resume": True, "fraction": r["position"] / r["duration"] if r["duration"] else 0})
        return out

    def forget_account(self, account):
        with self.lock, self.db:
            for table in ("cats", "items", "epg"):
                self.db.execute(f"DELETE FROM {table} WHERE account=?", (account,))
            self.forget_owner(account, everyone=True)

    def forget_owner(self, owner, everyone=False):
        """Apaga os dados de um perfil ou, com everyone, os de todos os perfis da conta."""
        with self.lock, self.db:
            for table in ("favs", "progress", "ratings"):
                self.db.execute(f"DELETE FROM {table} WHERE account=? OR (? AND account LIKE ?)",
                                (owner, everyone, owner + "/%"))


class Accounts:
    """Guarda as contas no chaveiro (Linux) ou cifradas pelo Windows; sem chaveiro, num arquivo 0600."""

    def __init__(self, folder, keyring=True):
        self.path = Path(folder) / "contas.json"
        self.secret = self.schema = None
        if keyring and not dpapi:
            try:
                import gi
                gi.require_version("Secret", "1")
                from gi.repository import Secret
                self.secret = Secret
                self.schema = Secret.Schema.new(APP_ID, Secret.SchemaFlags.NONE,
                                                {"what": Secret.SchemaAttributeType.STRING})
            except (ImportError, ValueError):
                pass
        self.data = self._load()

    def _load(self):
        if self.path.exists():
            data = self.path.read_bytes()
            text = (dpapi.unprotect(data) if dpapi else data).decode()
        else:
            text = None
            if self.secret:
                try:
                    text = self.secret.password_lookup_sync(self.schema, {"what": "accounts"}, None)
                except Exception:  # GLib.Error: chaveiro ausente ou desbloqueio recusado
                    text = None
        return json.loads(text) if text else {"accounts": [], "current": None}

    def save(self):
        text = json.dumps(self.data)
        if self.secret and not self.path.exists():
            try:
                if self.secret.password_store_sync(self.schema, {"what": "accounts"}, self.secret.COLLECTION_DEFAULT,
                                                   "Contas do Sintonia", text, None):
                    return
            except Exception:
                pass
        tmp = self.path.with_suffix(".tmp")
        data = dpapi.protect(text.encode()) if dpapi else text.encode()
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(data)
        os.replace(tmp, self.path)

    @property
    def all(self):
        return self.data["accounts"]

    @property
    def current(self):
        return next((a for a in self.all if a["id"] == self.data["current"]), None)

    def add(self, account):
        account["id"] = uuid.uuid4().hex
        self.all.append(account)
        self.select(account["id"])
        return account

    def select(self, account_id):
        self.data["current"] = account_id
        self.save()

    def remove(self, account_id):
        self.data["accounts"] = [a for a in self.all if a["id"] != account_id]
        if self.data["current"] == account_id:
            self.data["current"] = self.all[0]["id"] if self.all else None
        self.save()

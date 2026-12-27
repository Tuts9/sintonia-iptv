"""Acesso ao provedor: Xtream Codes, listas M3U e guia XMLTV. Sem dependência de interface."""
import base64
import binascii
import gzip
import io
import json
import re
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from xml.etree import ElementTree

from . import VERSION

DEFAULT_UA = f"Sintonia/{VERSION}"
# O mpv aceita pseudo-protocolos que leem arquivos locais; uma lista remota não pode usá-los.
STREAM_SCHEMES = {"http", "https", "rtmp", "rtmps", "rtsp", "rtp", "udp", "mms", "mmsh", "srt"}
VOD_EXT = {"mp4", "mkv", "avi", "mov", "m4v", "wmv", "flv", "webm", "mpg", "mpeg"}
WINDOWS_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\")
EPISODE_RE = re.compile(r"^(.*?)[\s._-]*[ST](\d{1,3})[\s._-]*EP?(\d{1,4})\b", re.I)


class ProviderError(Exception):
    """Mensagem já pronta para o usuário (nunca contém URL nem senha)."""


def as_list(value):
    if isinstance(value, list):
        return value
    return list(value.values()) if isinstance(value, dict) else []


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def is_stream_url(url):
    return urlsplit(url).scheme.lower() in STREAM_SCHEMES


def _open(url, user_agent, timeout):
    if urlsplit(url).scheme not in ("http", "https"):
        raise ProviderError("O endereço precisa começar com http:// ou https://")
    req = urllib.request.Request(url, headers={"User-Agent": user_agent or DEFAULT_UA,
                                               "Accept-Encoding": "gzip"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ProviderError(f"O servidor recusou o acesso ({e.code}). Confira usuário e senha; "
                                "se estiverem certos, tente outro User-Agent nas opções avançadas.") from None
        raise ProviderError(f"O servidor respondeu com erro {e.code}.") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise ProviderError("Não consegui conectar ao servidor. Confira o endereço e a internet.") from None


def fetch(url, user_agent=None, timeout=60):
    try:
        with _open(url, user_agent, timeout) as r:
            data = r.read()
    except OSError:
        raise ProviderError("A conexão caiu durante o download.") from None
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError, zlib.error):
            raise ProviderError("O servidor enviou dados corrompidos.") from None
    return data


def _b64(text):
    try:
        return base64.b64decode(text or "", validate=True).decode("utf-8", "replace").strip()
    except (binascii.Error, ValueError):
        return str(text)


def normalize_login(address, username, password):
    """Descobre o tipo da conta. Links get.php viram login Xtream, que oferece bem mais recursos."""
    address = address.strip()
    if address.startswith("/") or WINDOWS_PATH.match(address):
        return {"type": "m3u", "url": address}
    if "://" not in address:
        address = "http://" + address
    parts = urlsplit(address)
    if not parts.netloc:
        raise ProviderError("Endereço inválido.")
    q = parse_qs(parts.query)
    folder = re.sub(r"/[^/]*\.php$", "", parts.path).rstrip("/")
    server = f"{parts.scheme}://{parts.netloc}{folder}"
    if parts.path.endswith((".php",)) and q.get("username") and q.get("password"):
        return {"type": "xtream", "server": server,
                "username": q["username"][0], "password": q["password"][0]}
    if username.strip():
        return {"type": "xtream", "server": server,
                "username": username.strip(), "password": password.strip()}
    return {"type": "m3u", "url": address}


class Xtream:
    def __init__(self, account):
        self.server = account["server"].rstrip("/")
        self.user, self.password = account["username"], account["password"]
        self.ua = account.get("user_agent")
        self.live_ext = account.get("live_ext") or "ts"

    def call(self, action=None, timeout=60, **params):
        query = {"username": self.user, "password": self.password, **params}
        if action:
            query["action"] = action
        data = fetch(f"{self.server}/player_api.php?{urlencode(query)}", self.ua, timeout)
        try:
            return json.loads(data)
        except ValueError:
            raise ProviderError("O servidor não respondeu no formato Xtream esperado.") from None

    def login(self):
        info = as_dict(as_dict(self.call(timeout=20)).get("user_info"))
        if as_int(info.get("auth")) != 1:
            raise ProviderError("Usuário ou senha incorretos.")
        status = str(info.get("status") or "Active")
        if status.lower() != "active":
            names = {"expired": "vencida", "banned": "bloqueada", "disabled": "desativada"}
            raise ProviderError(f"Esta conta está {names.get(status.lower(), status)}.")
        return {"expires": as_int(info.get("exp_date")),
                "max_connections": as_int(info.get("max_connections"))}

    def catalog(self, kind):
        """Devolve (categorias, itens) de 'live', 'movie' ou 'series'."""
        cat_action, list_action, id_key, icon_key = {
            "live": ("get_live_categories", "get_live_streams", "stream_id", "stream_icon"),
            "movie": ("get_vod_categories", "get_vod_streams", "stream_id", "stream_icon"),
            "series": ("get_series_categories", "get_series", "series_id", "cover"),
        }[kind]
        cats = [(str(c.get("category_id")), str(c.get("category_name") or "Sem nome"))
                for c in as_list(self.call(cat_action)) if isinstance(c, dict)]
        items = []
        for s in as_list(self.call(list_action, timeout=180)):
            if not isinstance(s, dict) or s.get(id_key) in (None, ""):
                continue
            items.append({
                "id": str(s[id_key]), "name": str(s.get("name") or "Sem nome").strip(),
                "cat": str(s.get("category_id") or ""), "logo": str(s.get(icon_key) or ""),
                "rating": as_float(s.get("rating")), "ext": str(s.get("container_extension") or ""),
                "archive": as_int(s.get("tv_archive")) and as_int(s.get("tv_archive_duration"), 1),
                "added": as_int(s.get("added") or s.get("last_modified")),
                "epg_id": str(s.get("epg_channel_id") or ""),
            })
        return cats, items

    def movie_info(self, item_id):
        data = as_dict(self.call("get_vod_info", vod_id=item_id, timeout=20))
        return as_dict(data.get("info")), as_dict(data.get("movie_data"))

    def series_info(self, series_id):
        data = as_dict(self.call("get_series_info", series_id=series_id, timeout=30))
        raw = data.get("episodes")
        episodes = []
        for group in as_list(raw):
            for e in as_list(group):
                if not isinstance(e, dict) or e.get("id") in (None, ""):
                    continue
                info = as_dict(e.get("info"))
                number = as_int(e.get("episode_num"))
                episodes.append({
                    "id": str(e["id"]), "season": as_int(e.get("season"), 1), "episode": number,
                    "name": str(e.get("title") or f"Episódio {number}"),
                    "ext": str(e.get("container_extension") or "mp4"),
                    "logo": str(info.get("movie_image") or ""), "plot": str(info.get("plot") or ""),
                    "duration": str(info.get("duration") or ""),
                })
        episodes.sort(key=lambda e: (e["season"], e["episode"]))
        return as_dict(data.get("info")), episodes

    def epg(self, stream_id):
        listings = as_list(as_dict(
            self.call("get_simple_data_table", stream_id=stream_id, timeout=20)).get("epg_listings"))
        if not listings:
            listings = as_list(as_dict(
                self.call("get_short_epg", stream_id=stream_id, limit=20, timeout=20)).get("epg_listings"))
        out = []
        for e in listings:
            if not isinstance(e, dict):
                continue
            start, stop = as_int(e.get("start_timestamp")), as_int(e.get("stop_timestamp"))
            if start and stop > start:
                # 'start' vem no fuso do servidor, exatamente o que a URL de replay exige.
                out.append({"start": start, "stop": stop, "title": _b64(e.get("title")) or "Sem título",
                            "desc": _b64(e.get("description")), "local": str(e.get("start") or ""),
                            "archive": bool(as_int(e.get("has_archive")))})
        out.sort(key=lambda e: e["start"])
        return out

    def url(self, kind, item_id, ext=""):
        folder = {"live": "live", "movie": "movie", "episode": "series"}[kind]
        ext = ext or (self.live_ext if kind == "live" else "mp4")
        return (f"{self.server}/{folder}/{quote(self.user, safe='')}/{quote(self.password, safe='')}/"
                f"{quote(str(item_id), safe='')}.{quote(ext, safe='')}")

    def catchup_url(self, stream_id, programme):
        stamp = re.sub(r"^(\d{4}-\d\d-\d\d)[ T](\d\d):(\d\d).*$", r"\1:\2-\3", programme["local"])
        if not re.fullmatch(r"\d{4}-\d\d-\d\d:\d\d-\d\d", stamp):
            raise ProviderError("O provedor não informou o horário deste programa.")
        minutes = max(1, (programme["stop"] - programme["start"] + 59) // 60)
        return (f"{self.server}/timeshift/{quote(self.user, safe='')}/{quote(self.password, safe='')}/"
                f"{minutes}/{stamp}/{quote(str(stream_id), safe='')}.ts")


# --- M3U -----------------------------------------------------------------------------------------

ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')


def load_m3u(account):
    url = account["url"]
    if not url.startswith(("http://", "https://")):
        try:
            data = Path(url).read_bytes()
        except OSError:
            raise ProviderError("Não consegui abrir o arquivo da lista.") from None
    else:
        data = fetch(url, account.get("user_agent"), 180)
    return parse_m3u(data.decode("utf-8-sig", "replace"))


def parse_m3u(text):
    """Devolve ({kind: (categorias, itens)}, episódios, url_do_guia)."""
    if "#EXTM3U" not in text[:2048] and "#EXTINF" not in text[:65536]:
        raise ProviderError("Este endereço não devolveu uma lista M3U.")
    items = {"live": [], "movie": [], "series": []}
    cats = {"live": {}, "movie": {}, "series": {}}
    episodes, series, epg_url, meta, group, seen = [], {}, "", None, "", {}
    for line in io.StringIO(text):
        line = line.strip()
        if line.startswith("#EXTM3U"):
            attrs = dict(ATTR_RE.findall(line))
            epg_url = (attrs.get("url-tvg") or attrs.get("x-tvg-url") or "").split(",")[0]
        elif line.startswith("#EXTINF"):
            attrs = dict(ATTR_RE.findall(line))
            # Tira os atributos antes de procurar a vírgula: os valores também podem ter vírgulas.
            name = ATTR_RE.sub("", line).partition(",")[2].strip() or attrs.get("tvg-name") or "Sem nome"
            meta, group = {"name": name, "attrs": attrs}, attrs.get("group-title", "")
        elif line.startswith("#EXTGRP:"):
            group = group or line[8:].strip()
        elif line and not line.startswith("#"):
            if meta and is_stream_url(line):
                _add_m3u(meta, group or "Sem categoria", line, items, cats, episodes, series, seen)
            meta, group = None, ""
    if not any(items.values()):
        raise ProviderError("A lista está vazia.")
    return ({k: (list(cats[k].items()), items[k]) for k in items}, episodes, epg_url)


def _add_m3u(meta, group, url, items, cats, episodes, series, seen):
    name, attrs, path = meta["name"], meta["attrs"], urlsplit(url).path.lower()
    ext = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    match = EPISODE_RE.match(name)
    vod = ext in VOD_EXT or "/movie/" in path or "/series/" in path
    # O id não pode depender da posição na lista, senão favoritos quebram a cada atualização.
    key = f"{group}|{name}"
    seen[key] = seen.get(key, 0) + 1
    item_id = key if seen[key] == 1 else f"{key}|{seen[key]}"
    base = {"id": item_id, "name": name, "cat": group, "logo": attrs.get("tvg-logo", ""), "url": url,
            "ext": ext, "epg_id": attrs.get("tvg-id", "")}
    if vod and match:
        title = match[1].strip(" -._") or name
        parent = f"{group}|{title}"
        if parent not in series:
            series[parent] = True
            cats["series"][group] = group
            items["series"].append({**base, "id": parent, "name": title, "url": "", "ext": ""})
        episodes.append({**base, "parent": parent, "season": int(match[2]), "episode": int(match[3])})
        return
    kind = "movie" if vod else "live"
    cats[kind][group] = group
    items[kind].append(base)


# --- XMLTV ---------------------------------------------------------------------------------------

def xmltv_time(text):
    m = re.match(r"(\d{14})\s*([+-]\d{4})?", text or "")
    if not m:
        return 0
    if m[2]:
        return int(datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S%z").timestamp())
    return int(datetime.strptime(m[1], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp())


def load_xmltv(url, channels, since, until, user_agent=None):
    """Gera (canal, início, fim, título, descrição) só dos canais e do período pedidos."""
    source = io.BytesIO(fetch(url, user_agent, 180))
    try:
        root = None
        for event, el in ElementTree.iterparse(source, events=("start", "end")):
            if root is None:
                root = el
            if event != "end" or el.tag != "programme":
                continue
            channel = el.get("channel")
            if channel in channels:
                try:
                    start, stop = xmltv_time(el.get("start")), xmltv_time(el.get("stop"))
                except ValueError:
                    start = stop = 0
                if start and stop > since and start < until:
                    yield (channel, start, stop, el.findtext("title") or "Sem título",
                           el.findtext("desc") or "")
            root.clear()
    except ElementTree.ParseError:
        raise ProviderError("O guia de programação está em formato inválido.") from None

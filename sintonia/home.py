"""Tela "Para você": destaque rotativo e fileiras de sugestões."""
import random

from gi.repository import GLib, Gtk

from . import api
from .widgets import Rows, button, label, run_async


def backdrop(info):
    found = info.get("backdrop_path")
    if isinstance(found, list):
        found = found[0] if found else ""
    return str(found or "")


class Shelf(Gtk.Box):
    """Fileira horizontal com título e setas."""

    def __init__(self, window, title, rows, on_more=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        head = Gtk.Box(spacing=6, margin_start=16, margin_end=16)
        head.append(label(title, "title-4", hexpand=True))
        if on_more:
            more = Gtk.Button(label="Ver tudo", css_classes=["flat"])
            more.connect("clicked", lambda *_: on_more())
            head.append(more)
        wide = all(r["kind"] == "live" for r in rows)
        view = Gtk.ListView(orientation=Gtk.Orientation.HORIZONTAL, single_click_activate=True,
                            factory=window.card_factory(wide), model=Gtk.NoSelection(model=Rows(rows)),
                            css_classes=["shelf"])
        view.connect("activate", lambda _v, pos: window.activate_item(rows, pos))
        self.scroll = Gtk.ScrolledWindow(child=view, vscrollbar_policy=Gtk.PolicyType.NEVER, margin_start=10,
                                         hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                         height_request=168 if wide else 293)
        for icon, tip, way in (("go-previous-symbolic", "Voltar", -1), ("go-next-symbolic", "Avançar", 1)):
            head.append(button(icon, tip, lambda w=way: self._page(w)))
        self.append(head)
        self.append(self.scroll)

    def _page(self, way):
        a = self.scroll.get_hadjustment()
        a.set_value(a.get_value() + way * a.get_page_size() * 0.8)


class Hero(Gtk.Overlay):
    """Banner com título, sinopse e ações; troca sozinho enquanto está visível."""
    SECONDS = 9

    def __init__(self, window, items):
        super().__init__(css_classes=["hero"], overflow=Gtk.Overflow.HIDDEN, margin_start=16, margin_end=16,
                         margin_top=12)
        self.window, self.items, self.index, self.timer = window, items, 0, 0
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        self.set_child(Gtk.Box(height_request=340))
        self.add_overlay(self.picture)
        self.add_overlay(Gtk.Box(css_classes=["hero-shade"]))
        self.kicker, self.name = label("", "caption-heading", "hero-kicker"), label("", "hero-title")
        self.facts, self.plot = label("", "dim-label"), label("", wrap=True, lines=3)
        self.plot.set_ellipsize(3)
        self.plot.set_max_width_chars(60)
        play = Gtk.Button(label="Ver detalhes", css_classes=["suggested-action", "pill"])
        play.connect("clicked", lambda *_: window.activate_item([self.items[self.index]], 0))
        lucky = Gtk.Button(label="Surpreenda-me", css_classes=["pill"], tooltip_text="Sorteia algo bem avaliado")
        lucky.connect("clicked", lambda *_: window.surprise())
        actions = Gtk.Box(spacing=10, margin_top=6)
        for w in (play, lucky, button("go-previous-symbolic", "Anterior", lambda: self.step(-1)),
                  button("go-next-symbolic", "Próximo", lambda: self.step(1))):
            actions.append(w)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.START,
                       valign=Gtk.Align.END, margin_start=28, margin_bottom=24, margin_end=28)
        for w in (self.kicker, self.name, self.facts, self.plot, actions):
            text.append(w)
        self.add_overlay(text)
        self.connect("map", lambda *_: self._restart())
        self.connect("unmap", lambda *_: self._stop())
        self.step(0)

    def _stop(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def _restart(self):
        self._stop()
        self.timer = GLib.timeout_add_seconds(self.SECONDS, lambda: self.step(1) or True)

    def step(self, delta):
        if delta and self.timer and GLib.main_current_source().get_id() != self.timer:
            self._restart()
        self.index = (self.index + delta) % len(self.items)
        item = self.items[self.index]
        self.kicker.set_label("FILME EM DESTAQUE" if item["kind"] == "movie" else "SÉRIE EM DESTAQUE")
        self.name.set_label(item["name"])
        self.facts.set_label(f"★ {item['rating']:.1f}")
        self.plot.set_label("")
        self.picture.set_paintable(None)
        self.window.app.load_info(item, lambda info: self._fill(item, info))

    def _fill(self, item, info):
        if self.items[self.index] is not item:
            return
        self.plot.set_label(str(info.get("plot") or ""))
        self.facts.set_label("  ·  ".join(str(x) for x in (f"★ {item['rating']:.1f}", info.get("genre"),
                                                           info.get("releasedate") or info.get("releaseDate")) if x))
        url = backdrop(info) or item["logo"]
        self.window.app.images.load(url, 1280, 720, lambda: self.items[self.index] is item, self.picture.set_paintable)


class Home(Gtk.ScrolledWindow):
    def __init__(self, window):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.window, self.token = window, 0

    def refresh(self):
        app = self.window.app
        self.token += 1
        token, account, owner = self.token, app.account["id"], app.owner
        run_async(app.pool, lambda: self._collect(app.store, account, owner),
                  lambda found: token == self.token and self._show(*found),
                  lambda e: self.window.app.toast(self.window.explain(e)))

    @staticmethod
    def _collect(store, account, owner):
        movies, series = store.highlights(account, owner, "movie", 60), store.highlights(account, owner, "series", 60)
        hero = random.sample(movies[:30], min(4, len(movies[:30]))) + random.sample(series[:30], min(3, len(series[:30])))
        random.shuffle(hero)
        shelves = [("Continuar assistindo", store.recent(owner, False), "continue"),
                   ("Minha lista", store.items(account, ["movie", "series"], owner=owner), None),
                   ("Novidades nas suas séries", store.renewed_series(account, owner), None),
                   ("Canais recentes", store.recent(owner, True), "recent")]
        for seed in store.seeds(account, owner):
            shelves.append((f"Porque você assistiu {seed['name']}", store.similar(account, owner, seed), None))
        shelves += [("Filmes bem avaliados", movies[:30], None), ("Séries bem avaliadas", series[:30], None),
                    ("Filmes adicionados recentemente", store.picks(account, owner, "movie"), None),
                    ("Séries atualizadas recentemente", store.picks(account, owner, "series"), None)]
        cats = [("movie", c["id"], c["name"]) for c in store.categories(account, "movie")]
        for kind, cat, name in random.sample(cats, min(3, len(cats))):
            shelves.append((f"Explorar: {name.strip()}",
                            store.picks(account, owner, kind, "i.cat=?", (cat,), "random()"), None))
        return hero, [s for s in shelves if s[1]]

    def _show(self, hero, shelves):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_bottom=24)
        if hero:
            box.append(Hero(self.window, hero))
        for title, rows, key in shelves:
            more = (lambda k=key: self.window.select_category(k)) if key else None
            box.append(Shelf(self.window, title, rows, more))
        if not hero and not shelves:
            text = "Baixando catálogo…" if self.window.syncing else "Nada para mostrar neste perfil"
            box.append(label(text, "title-3", margin_top=120, halign=Gtk.Align.CENTER))
        self.set_child(box)

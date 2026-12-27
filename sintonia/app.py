"""Aplicativo: login, catálogo, detalhes e navegação."""
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_ID, APP_NAME, VERSION, api
from .dialogs import ProfilesPage, ask_pin, show_preferences
from .home import Home, Shelf, backdrop
from .images import Images
from .player import Player
from .store import Accounts, Store
from .widgets import Rows, Thumb, button, label, on_main, run_async

SECTIONS = [("home", "Início", "user-home-symbolic"), ("live", "TV ao vivo", "video-display-symbolic"),
            ("movie", "Filmes", "video-x-generic-symbolic"), ("series", "Séries", "view-list-symbolic")]
HOME = [("foryou", "Para você"), ("continue", "Continuar assistindo"), ("recent", "Canais recentes"), ("live", "Canais favoritos"),
        ("movie", "Filmes da minha lista"), ("series", "Séries da minha lista")]
ORDERS = [("default", "Ordem do provedor"), ("name", "Nome"), ("recent", "Adicionados recentemente"),
          ("rating", "Avaliação")]
REFRESH_AFTER = 12 * 3600


class App(Adw.Application):
    def __init__(self):
        # No Windows não há D-Bus de sessão para a instância única do GApplication.
        flags = Gio.ApplicationFlags.NON_UNIQUE if sys.platform == "win32" else Gio.ApplicationFlags.DEFAULT_FLAGS
        super().__init__(application_id=APP_ID, flags=flags)
        self.window = None
        self.inhibit_cookie = 0

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.data_dir = Path(GLib.get_user_data_dir()) / "sintonia"
        self.store = Store(self.data_dir)
        self.accounts = Accounts(self.data_dir, keyring="SINTONIA_SEM_CHAVEIRO" not in os.environ)
        self.images = Images(Path(GLib.get_user_cache_dir()) / "sintonia" / "capas")
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="rede")
        self.settings_path = self.data_dir / "ajustes.json"
        try:
            self.settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.settings = {}
        self.epg_cache, self.info_cache = {}, {}
        self.favorites, self.watched = set(), set()
        if not self.settings.get("profiles"):
            # O perfil de id vazio herda favoritos e progresso de antes de existirem perfis.
            self.settings["profiles"] = [{"id": "", "name": "Principal", "kids": False}]
        GLib.timeout_add_seconds(15, self._check_reminders)
        Gtk.Window.set_default_icon_name(APP_ID)
        # Temas de terceiros costumam ter SVGs que o GTK4 não abre; o Adwaita sempre funciona.
        Gtk.Settings.get_default().set_property("gtk-icon-theme-name", "Adwaita")
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        for name, callback in (("refresh", lambda *_: self.window.sync()), ("accounts", lambda *_: self.window.show_accounts()),
                               ("about", lambda *_: self.window.show_about()),
                               ("profiles", lambda *_: self.window.show_profiles()),
                               ("preferences", lambda *_: self.window.show_preferences())):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

    def do_activate(self):
        if not self.window:
            self.window = Window(self)
            self.window.start()
        self.window.present()

    def do_shutdown(self):
        if self.window:
            self.window.player.close()
        self.save_settings()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.images.pool.shutdown(wait=False, cancel_futures=True)
        Adw.Application.do_shutdown(self)

    @property
    def account(self):
        return self.accounts.current

    # Preferências e perfis
    def pref(self, key, default=None):
        return self.settings.get(key, default)

    def set_pref(self, key, value):
        self.settings[key] = value
        self.save_settings()

    def save_settings(self):
        tmp = self.settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.settings), encoding="utf-8")
        os.replace(tmp, self.settings_path)

    @property
    def profiles(self):
        return self.settings["profiles"]

    @property
    def profile(self):
        return next((p for p in self.profiles if p["id"] == self.settings.get("profile", "")), self.profiles[0])

    @property
    def owner(self):
        """Dono de favoritos e progresso: a conta combinada com o perfil."""
        return self.account["id"] + (f"/{self.profile['id']}" if self.profile["id"] else "")

    def apply_profile(self):
        self.store.kids_only = self.profile["kids"]
        self.store.hide_adult = bool(self.pref("hide_adult"))
        if self.account:
            self.store.classify(self.account["id"])
            self.reload_marks()

    def reload_marks(self):
        self.favorites, self.watched = self.store.favorites(self.owner), self.store.watched(self.owner)

    def delete_profile(self, profile):
        for account in self.accounts.all:
            self.store.forget_owner(f"{account['id']}/{profile['id']}")
        self.profiles.remove(profile)
        self.save_settings()
        self.apply_profile()

    def load_info(self, item, done):
        """Ficha de filme ou série (sinopse, fundo, trailer), com cache na sessão."""
        account = self.account
        key = (account["id"], item["kind"], item["id"])
        if key in self.info_cache or account["type"] == "m3u":
            done(self.info_cache.get(key, {}))
            return

        def work():
            client = api.Xtream(account)
            return (client.movie_info if item["kind"] == "movie" else client.series_info)(item["id"])[0]

        def store(info):
            self.info_cache[key] = info
            done(info)
        run_async(self.pool, work, store, lambda _e: done({}))

    # Lembretes de programas
    def toggle_reminder(self, channel, programme):
        found = self.reminder(channel, programme)
        reminders = self.settings.setdefault("reminders", [])
        if found:
            reminders.remove(found)
        else:
            reminders.append({"account": self.account["id"], "start": programme["start"], "title": programme["title"],
                              "media": {k: channel[k] for k in ("kind", "id", "name", "logo", "archive") if channel.get(k)}})
        self.save_settings()
        return not found

    def reminder(self, channel, programme):
        return next((r for r in self.settings.get("reminders", []) if r["account"] == self.account["id"]
                     and r["media"]["id"] == channel["id"] and r["start"] == programme["start"]), None)

    def _check_reminders(self):
        now = time.time()
        due = [r for r in self.settings.get("reminders", []) if r["start"] <= now + 60]
        for r in due:
            self.settings["reminders"].remove(r)
            if self.window and self.account and r["account"] == self.account["id"] and now < r["start"] + 600 \
                    and self.store.allowed(r["media"]):
                note = Gio.Notification.new(f"Vai começar: {r['title']}")
                note.set_body(r["media"]["name"])
                self.send_notification(None, note)
                toast = Adw.Toast(title=GLib.markup_escape_text(f"{r['title']} · {r['media']['name']}"),
                                  button_label="Assistir", timeout=30)
                toast.connect("button-clicked", lambda _t, m=r["media"]: self.window.play([m], 0))
                self.window.toasts.add_toast(toast)
        if due:
            self.save_settings()
        return True

    def toast(self, text):
        self.window.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text)))

    def keep_awake(self, on):
        if on and not self.inhibit_cookie:
            self.inhibit_cookie = self.inhibit(self.window, Gtk.ApplicationInhibitFlags.IDLE, "Reproduzindo vídeo")
        elif not on and self.inhibit_cookie:
            self.uninhibit(self.inhibit_cookie)
            self.inhibit_cookie = 0

    def toggle_favorite(self, kind, item_id):
        key, on = (kind, item_id), (kind, item_id) not in self.favorites
        self.store.set_favorite(self.owner, kind, item_id, on)
        (self.favorites.add if on else self.favorites.discard)(key)
        return on

    def stream_url(self, media):
        if self.account["type"] == "m3u":
            item = self.store.item(self.account["id"], media["kind"], media["id"])
            if not item:
                raise api.ProviderError("Este item não está mais na lista do provedor.")
            return item["url"]
        client = api.Xtream(self.account)
        if media["kind"] == "catchup":
            return client.catchup_url(media["id"], media["programme"])
        return client.url(media["kind"], media["id"], media.get("ext", ""))

    def load_epg(self, media):
        """Roda fora da thread da interface."""
        account = self.account
        if account["type"] == "m3u":
            item = self.store.item(account["id"], "live", media["id"]) or {}
            return self.store.epg(account["id"], item.get("epg_id") or "")
        key = (account["id"], media["id"])
        saved = self.epg_cache.get(key)
        if not saved or time.time() - saved[0] > 1800:
            saved = self.epg_cache[key] = (time.time(), api.Xtream(account).epg(media["id"]))
        return saved[1]


def media_from(item, **extra):
    keys = ("kind", "id", "name", "logo", "ext", "parent", "season", "episode", "archive")
    return {**{k: item[k] for k in keys if item.get(k)}, **extra}


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME, default_width=1280, default_height=800)
        self.app = app
        self.section, self.category, self.syncing, self.search_id = "home", "foryou", False, 0
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.root_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        overlay = Gtk.Overlay(child=self.root_stack)
        self.toasts.set_child(overlay)
        self.nav = Adw.NavigationView()
        self.player = Player(app)
        self.player.connect("closed", self._player_closed)
        self.root_stack.add_named(self._login_page(), "login")
        self.root_stack.add_named(self.nav, "browse")
        self.profiles_page = ProfilesPage(self)
        self.root_stack.add_named(self.profiles_page, "profiles")
        # O player fica por cima, e não numa página, para virar miniatura sem interromper o vídeo.
        self.player.set_visible(False)
        self.player.connect("mini", self._player_mini)
        overlay.add_overlay(self.player)
        self.nav.add(self._browser_page())
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

    def start(self):
        if not self.app.account:
            self.show_login()
            return
        if len(self.app.profiles) > 1:
            self.show_profiles()
        else:
            self._enter()
        age = time.time() - self.app.settings.get("synced", {}).get(self.app.account["id"], 0)
        if age > REFRESH_AFTER or not self.app.store.has_items(self.app.account["id"]):
            self.sync()

    # Perfis
    def show_profiles(self):
        if not self.app.account:
            return
        self.player.close()
        self.profiles_page.refresh()
        self.root_stack.set_visible_child_name("profiles")

    def choose_profile(self, profile):
        def enter():
            self.app.set_pref("profile", profile["id"])
            self.section, self.category = "home", "foryou"
            self._enter()
        if not profile["kids"] and any(p["kids"] for p in self.app.profiles):
            ask_pin(self, f"Entrar no perfil {profile['name']}.", enter)
        else:
            enter()

    def profile_changed(self):
        self.avatar.set_text(self.app.profile["name"])
        self.show_section(self.section)

    def show_preferences(self):
        if self.app.account:
            ask_pin(self, "Abrir as preferências.", lambda: show_preferences(self))

    # Login
    def _login_page(self):
        self.f_name = Adw.EntryRow(title="Nome da conta (opcional)")
        self.f_server = Adw.EntryRow(title="Servidor ou link da lista M3U")
        self.f_user = Adw.EntryRow(title="Usuário")
        self.f_pass = Adw.PasswordEntryRow(title="Senha")
        self.f_agent = Adw.EntryRow(title="User-Agent")
        self.f_hls = Adw.SwitchRow(title="Usar HLS nos canais ao vivo", subtitle="Tente se os canais não abrirem")
        pick = button("document-open-symbolic", "Abrir arquivo .m3u", self._pick_file)
        self.f_server.add_suffix(pick)
        group = Adw.PreferencesGroup()
        for row in (self.f_name, self.f_server, self.f_user, self.f_pass):
            group.add(row)
        advanced = Adw.ExpanderRow(title="Opções avançadas")
        advanced.add_row(self.f_agent)
        advanced.add_row(self.f_hls)
        more = Adw.PreferencesGroup()
        more.add(advanced)
        self.login_error = label("", "error", wrap=True, visible=False)
        self.login_button = Gtk.Button(label="Entrar", halign=Gtk.Align.CENTER, css_classes=["suggested-action", "pill"])
        self.login_button.connect("clicked", lambda *_: self._login())
        for row in (self.f_server, self.f_user, self.f_pass):
            row.connect("entry-activated", lambda *_: self._login())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, valign=Gtk.Align.CENTER,
                      margin_top=24, margin_bottom=24, margin_start=16, margin_end=16)
        box.append(Gtk.Image(file=str(Path(__file__).with_name("sintonia.svg")), pixel_size=96))
        box.append(Gtk.Label(label=APP_NAME, css_classes=["title-1"]))
        box.append(Gtk.Label(label="Entre com os dados do seu provedor. Se for lista M3U, deixe usuário e senha em branco.",
                             wrap=True, justify=Gtk.Justification.CENTER, css_classes=["dim-label"]))
        for w in (group, more, self.login_error, self.login_button):
            box.append(w)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=Adw.Clamp(child=box, maximum_size=520)))
        header = Adw.HeaderBar(show_title=False)
        self.login_back = button("go-previous-symbolic", "Voltar", self._enter)
        header.pack_start(self.login_back)
        view.add_top_bar(header)
        return view

    def show_login(self):
        self.login_back.set_visible(bool(self.app.account))
        self.root_stack.set_visible_child_name("login")

    def _pick_file(self):
        def done(dialog, result):
            try:
                self.f_server.set_text(dialog.open_finish(result).get_path() or "")
            except GLib.Error:
                pass  # cancelado
        Gtk.FileDialog(title="Escolha a lista M3U").open(self, None, done)

    def _login(self):
        if not self.login_button.get_sensitive():
            return
        address, name = self.f_server.get_text(), self.f_name.get_text().strip()
        if not address.strip():
            self._login_failed("Informe o servidor ou o link da lista.")
            return
        user, password = self.f_user.get_text(), self.f_pass.get_text()
        extra = {"user_agent": self.f_agent.get_text().strip() or None, "live_ext": "m3u8" if self.f_hls.get_active() else "ts"}
        self.login_error.set_visible(False)
        self.login_button.set_sensitive(False)
        self.login_button.set_label("Conectando…")

        def work():
            account = {**api.normalize_login(address, user, password), **extra}
            if account["type"] == "xtream":
                account.update(api.Xtream(account).login())
            else:
                api.load_m3u(account)
            return account

        def done(account):
            account["name"] = name or account.get("username") or "Minha lista"
            self.app.accounts.add(account)
            self._login_reset()
            for row in (self.f_name, self.f_server, self.f_user, self.f_pass):
                row.set_text("")
            self._enter()
            self.sync()
        run_async(self.app.pool, work, done, lambda e: self._login_failed(self.explain(e)))

    def _login_reset(self):
        self.login_button.set_sensitive(True)
        self.login_button.set_label("Entrar")

    def _login_failed(self, text):
        self._login_reset()
        self.login_error.set_label(text)
        self.login_error.set_visible(True)

    @staticmethod
    def explain(error):
        return str(error) if isinstance(error, api.ProviderError) else f"Erro inesperado ({type(error).__name__})."

    # Catálogo
    def _browser_page(self):
        header = Adw.HeaderBar()
        self.tabs = {}
        switcher = Gtk.Box(css_classes=["linked"])
        for key, title, icon in SECTIONS:
            tab = Gtk.ToggleButton(child=Adw.ButtonContent(icon_name=icon, label=title))
            if self.tabs:
                tab.set_group(self.tabs["home"])
            tab.connect("toggled", lambda b, k=key: b.get_active() and self.show_section(k))
            self.tabs[key] = tab
            switcher.append(tab)
        header.set_title_widget(switcher)
        menu = Gio.Menu()
        menu.append("Trocar de perfil", "app.profiles")
        menu.append("Atualizar catálogo", "app.refresh")
        menu.append("Preferências", "app.preferences")
        menu.append("Contas", "app.accounts")
        menu.append("Sobre e atalhos", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))
        self.avatar = Adw.Avatar(size=26, show_initials=True)
        who = Gtk.Button(child=self.avatar, tooltip_text="Trocar de perfil", css_classes=["flat", "circular"])
        who.connect("clicked", lambda *_: self.show_profiles())
        header.pack_end(who)
        self.search = Gtk.SearchEntry(placeholder_text="Buscar (Ctrl+F)", width_chars=24)
        self.search.connect("search-changed", lambda *_: self.reload())
        self.search.connect("stop-search", lambda *_: self.search.set_text(""))
        header.pack_start(self.search)

        self.cat_list = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.cat_list.connect("row-selected", self._category_selected)
        side = Gtk.ScrolledWindow(child=self.cat_list, hscrollbar_policy=Gtk.PolicyType.NEVER, width_request=240)

        self.heading = label("", "title-2", hexpand=True)
        self.order = Gtk.DropDown.new_from_strings([o[1] for o in ORDERS])
        self.order.set_valign(Gtk.Align.CENTER)
        self.order.connect("notify::selected", lambda *_: self.reload())
        top = Gtk.Box(spacing=12, margin_top=12, margin_bottom=6, margin_start=18, margin_end=18)
        top.append(self.heading)
        top.append(self.order)
        self.grid = Gtk.GridView(single_click_activate=True, max_columns=12, min_columns=2,
                                 margin_start=10, margin_end=10)
        self.grid.connect("activate", lambda _g, pos: self.activate_item(self.rows, pos))
        self.empty = Adw.StatusPage(icon_name="video-x-generic-symbolic")
        self.content = Gtk.Stack(vexpand=True)
        self.grid_scroll = Gtk.ScrolledWindow(child=self.grid, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.content.add_named(self.grid_scroll, "grid")
        self.content.add_named(self.empty, "empty")
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.top_row = top
        self.home = Home(self)
        self.content.add_named(self.home, "home")
        main.append(top)
        main.append(self.content)
        body = Gtk.Box()
        body.append(side)
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        body.append(main)
        self.banner = Adw.Banner()
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        self.rows = []
        return Adw.NavigationPage(child=view, title=APP_NAME, tag="browser")

    def _enter(self):
        self.app.apply_profile()
        self.avatar.set_text(self.app.profile["name"])
        self.root_stack.set_visible_child_name("browse")
        self.nav.pop_to_tag("browser")
        self.tabs[self.section].set_active(True)
        self.show_section(self.section)

    def sync(self):
        account = self.app.account
        if not account or self.syncing:
            return
        self.syncing = True
        self.banner.set_title("Atualizando catálogo…")
        self.banner.set_revealed(True)

        def finish(text):
            self.syncing = False
            if self.app.account:
                self.app.apply_profile()
            self.banner.set_revealed(False)
            if text:
                self.app.toast(text)
            if self.app.account and self.app.account["id"] == account["id"]:
                self.show_section(self.section, keep=True)

        def done(errors):
            self.app.settings.setdefault("synced", {})[account["id"]] = time.time()
            finish("; ".join(errors) if errors else "Catálogo atualizado.")
        notify = lambda text: on_main(lambda: self.banner.set_title(text))
        run_async(self.app.pool, lambda: self.app.store.sync(account, notify), done,
                  lambda e: finish(self.explain(e)))

    def show_section(self, section, keep=False):
        previous = self.category if keep else None
        self.section = section
        if section == "home":
            entries = HOME
        else:
            cats = self.app.store.categories(self.app.account["id"], section)
            entries = [("*", "Todos"), ("fav", "★ Favoritos" if section == "live" else "★ Minha lista"), *(("c:" + c["id"], c["name"]) for c in cats)]
        self.cat_list.handler_block_by_func(self._category_selected)
        self.cat_list.remove_all()
        chosen = None
        for key, name in entries:
            row = Gtk.ListBoxRow(child=label(name, margin_top=4, margin_bottom=4), tooltip_text=name)
            row.key, row.name = key, name
            self.cat_list.append(row)
            if key == previous:
                chosen = row
        self.cat_list.handler_unblock_by_func(self._category_selected)
        self.cat_list.select_row(chosen or self.cat_list.get_row_at_index(0))

    def select_category(self, key):
        for i in range(len(HOME)):
            row = self.cat_list.get_row_at_index(i)
            if row and row.key == key:
                self.cat_list.select_row(row)

    def _category_selected(self, _list, row):
        if row:
            self.category, self.category_name = row.key, row.name
            if self.search.get_text():
                self.search.set_text("")  # dispara reload por search-changed
            self.reload()

    def reload(self):
        if not self.app.account:
            return
        store, aid = self.app.store, self.app.account["id"]
        text = self.search.get_text().strip()
        for_you = self.section == "home" and self.category == "foryou" and not text
        self.top_row.set_visible(not for_you)
        if for_you:
            self.rows = []
            self.content.set_visible_child_name("home")
            self.home.refresh()
            return
        order = ORDERS[self.order.get_selected()][0]
        self.order.set_visible(self.section in ("movie", "series"))
        if self.section not in ("movie", "series"):
            order = "default"
        if text:
            kinds = ["live", "movie", "series"] if self.section == "home" else [self.section]
            rows, title = store.items(aid, kinds, search=text, order=order), f"Resultados para “{text}”"
        elif self.section == "home":
            title = self.category_name
            rows = (store.recent(self.app.owner, self.category == "recent") if self.category in ("continue", "recent")
                    else store.items(aid, [self.category], owner=self.app.owner))
        else:
            title = self.category_name
            rows = store.items(aid, [self.section], cat=self.category[2:] if self.category.startswith("c:") else None,
                               owner=self.app.owner if self.category == "fav" else None, order=order)
        self.rows = rows
        self.heading.set_label(f"{title}  ·  {len(rows):,}".replace(",", ".") if rows else title)
        if rows:
            self.grid.set_factory(self.card_factory(wide=all(r["kind"] in ("live", "episode") for r in rows[:50])))
            self.grid.set_model(Gtk.NoSelection(model=Rows(rows)))
            self.grid_scroll.get_vadjustment().set_value(0)
            self.content.set_visible_child_name("grid")
        else:
            loading = self.syncing and not text and self.section != "home"
            self.empty.set_title("Baixando catálogo…" if loading else "Nada por aqui")
            self.empty.set_description("" if loading else "Nenhum resultado para essa busca." if text else
                                       "O que você assistir ou favoritar aparece nesta tela." if self.section == "home"
                                       else "Esta categoria está vazia.")
            self.content.set_visible_child_name("empty")

    def card_factory(self, wide):
        width, height = (176, 100) if wide else (150, 225)
        factory = Gtk.SignalListItemFactory()

        def setup(_f, item):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["card-item"],
                          halign=Gtk.Align.CENTER)
            box.thumb = Thumb(self.app.images, width, height)
            box.star = Gtk.Image(icon_name="starred-symbolic", halign=Gtk.Align.END, valign=Gtk.Align.START,
                                 css_classes=["fav-badge"])
            box.seen = Gtk.Image(icon_name="object-select-symbolic", halign=Gtk.Align.START, valign=Gtk.Align.START,
                                 css_classes=["seen-badge"], tooltip_text="Assistido")
            box.thumb.add_overlay(box.seen)
            box.bar = Gtk.ProgressBar(valign=Gtk.Align.END)
            box.thumb.add_overlay(box.star)
            box.thumb.add_overlay(box.bar)
            box.text = label("", "card-name", width_chars=10, max_width_chars=10, lines=2, wrap=True)
            box.text.set_ellipsize(3)
            box.text.set_size_request(width, 36)
            box.text.set_valign(Gtk.Align.START)
            box.text.set_yalign(0)
            box.append(box.thumb)
            box.append(box.text)
            right = Gtk.GestureClick(button=3)
            right.connect("pressed", lambda _g, _n, x, y: self._card_menu(box, x, y))
            box.add_controller(right)
            item.set_child(box)

        def bind(_f, item):
            box, data = item.get_child(), item.get_item().data
            box.data = data
            box.thumb.show(data.get("logo") or "", data["name"], data["kind"] not in ("live",))
            box.text.set_label(data["name"])
            box.set_tooltip_text(data["name"])
            box.star.set_visible((data["kind"], data["id"]) in self.app.favorites)
            box.seen.set_visible((data["kind"], data["id"]) in self.app.watched)
            box.bar.set_visible(bool(data.get("fraction")))
            box.bar.set_fraction(data.get("fraction") or 0)

        def unbind(_f, item):
            item.get_child().thumb.url = None
        factory.connect("setup", setup)
        factory.connect("bind", bind)
        factory.connect("unbind", unbind)
        return factory

    def _card_menu(self, box, x, y):
        """Menu do botão direito num cartão."""
        data, app = box.data, self.app
        kind, item_id = data["kind"], data["id"]
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        spot = Gdk.Rectangle()
        spot.x, spot.y, spot.width, spot.height = int(x), int(y), 1, 1
        popover = Gtk.Popover(child=column, pointing_to=spot, has_arrow=False)
        popover.set_parent(box)
        popover.connect("closed", lambda p: GLib.idle_add(p.unparent))

        def add(text, action):
            b = Gtk.Button(child=label(text), css_classes=["flat"])
            b.connect("clicked", lambda *_: (popover.popdown(), action()))
            column.append(b)
        if kind in ("live", "movie", "series"):
            on = (kind, item_id) in app.favorites
            add("Remover da lista" if on else "Adicionar à minha lista", lambda: self._toggle_card(box))
        if kind in ("movie", "series"):
            add("Gostei", lambda: self._rate(kind, item_id, 1))
            add("Não gostei", lambda: self._rate(kind, item_id, -1))
        if kind == "movie" and not data.get("resume"):
            seen = (kind, item_id) in app.watched
            add("Marcar como não assistido" if seen else "Marcar como assistido",
                lambda: (self.mark_watched(media_from(data), not seen), box.seen.set_visible(not seen)))
        if data.get("resume"):
            add("Remover do histórico", lambda: (app.store.clear_progress(app.owner, kind, item_id), self.reload()))
        popover.popup()

    def _rate(self, kind, item_id, value):
        self.app.store.rate(self.app.owner, kind, item_id, value)
        self.app.toast({1: "Vamos sugerir mais títulos assim.", -1: "Não vamos mais sugerir este título.",
                        0: "Avaliação removida."}[value])

    def mark_watched(self, media, on):
        store, owner = self.app.store, self.app.owner
        if on:
            _pos, duration = store.progress(owner, media["kind"], media["id"])
            store.save_progress(owner, media, duration or 1, duration or 1)
        else:
            store.clear_progress(owner, media["kind"], media["id"])
        self.app.reload_marks()

    def surprise(self):
        store, aid, owner = self.app.store, self.app.account["id"], self.app.owner
        found = store.highlights(aid, owner, "movie", 400) + store.highlights(aid, owner, "series", 150)
        if found:
            self.activate_item([random.choice(found)], 0)
        else:
            self.app.toast("Não encontrei nada para sugerir.")

    def _toggle_card(self, box):
        if box.data["kind"] in ("live", "movie", "series"):
            on = self.app.toggle_favorite(box.data["kind"], box.data["id"])
            box.star.set_visible(on)
            self.app.toast("Adicionado à sua lista." if on else "Removido da sua lista.")

    # Abrir itens
    def activate_item(self, rows, position):
        item = rows[position]
        if item["kind"] == "live":
            channels = [r for r in rows if r["kind"] == "live"]
            self.play([media_from(r) for r in channels], channels.index(item))
        elif item["kind"] == "series":
            self.show_series(item)
        elif item["kind"] == "episode":
            self.play([media_from(item, subtitle=item.get("subtitle", ""))], 0)
        elif item.get("resume"):
            self.play([media_from(item)], 0)
        else:
            self.show_movie(item)

    def play(self, queue, index):
        self.player.set_visible(True)
        self.player.set_mini(False)
        self.player.open(queue, index)

    def _player_closed(self, _):
        self.app.keep_awake(False)
        self.player.set_visible(False)
        if self.app.account:
            self.app.reload_marks()
            if self.section == "home":
                self.reload()

    def _player_mini(self, _player, mini):
        if mini and self.app.account and self.section == "home":
            self.reload()

    def _details(self, item):
        """Página de detalhes; devolve as partes que cada tipo preenche."""
        thumb = Thumb(self.app.images, 220, 330)
        thumb.set_valign(Gtk.Align.START)
        thumb.show(item.get("logo") or "", item["name"], True)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        info.append(label(item["name"], "title-1", wrap=True))
        facts, plot = label("", "dim-label", wrap=True), label("Carregando…", wrap=True)
        actions = Gtk.Box(spacing=10)
        star = Gtk.Button(css_classes=["pill"])
        extras = Gtk.Box(spacing=6)

        def paint():
            on = (item["kind"], item["id"]) in self.app.favorites
            star.set_child(Adw.ButtonContent(icon_name="starred-symbolic" if on else "non-starred-symbolic",
                                             label="Na minha lista" if on else "Minha lista"))
        star.connect("clicked", lambda *_: (self.app.toggle_favorite(item["kind"], item["id"]), paint()))
        paint()
        votes = {}

        def vote(value):
            current = self.app.store.rating(self.app.owner, item["kind"], item["id"])
            self._rate(item["kind"], item["id"], 0 if current == value else value)
            paint_votes()

        def paint_votes():
            current = self.app.store.rating(self.app.owner, item["kind"], item["id"])
            for value, b in votes.items():
                (b.add_css_class if current == value else b.remove_css_class)("suggested-action")
        for value, text in ((1, "Gostei"), (-1, "Não gostei")):
            votes[value] = Gtk.Button(label=text)
            votes[value].connect("clicked", lambda _b, v=value: vote(v))
            extras.append(votes[value])
        paint_votes()
        trailer = Gtk.Button(child=Adw.ButtonContent(icon_name="media-playback-start-symbolic", label="Trailer"),
                             visible=False, tooltip_text="Abre no navegador")
        extras.append(trailer)
        for w in (facts, actions, extras, plot):
            info.append(w)
        columns = Gtk.Box(spacing=28)
        columns.append(thumb)
        columns.append(info)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                      margin_start=24, margin_end=24)
        box.append(columns)
        backdrop_picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, css_classes=["backdrop"])
        stage = Gtk.Overlay(child=Gtk.Box(css_classes=["details"]))
        stage.add_overlay(backdrop_picture)
        stage.add_overlay(Gtk.Box(css_classes=["backdrop-shade"]))
        stage.add_overlay(Gtk.ScrolledWindow(child=Adw.Clamp(child=box, maximum_size=1100),
                                             hscrollbar_policy=Gtk.PolicyType.NEVER))
        view = Adw.ToolbarView(content=stage)
        view.add_top_bar(Adw.HeaderBar())
        similar = self.app.store.similar(self.app.account["id"], self.app.owner, item) if item.get("cat") else []
        page = Adw.NavigationPage(child=view, title=item["name"])

        def fill(data):
            rating = api.as_float(data.get("rating")) or api.as_float(item.get("rating"))
            facts.set_label("  ·  ".join(str(x) for x in (
                data.get("releasedate") or data.get("releaseDate"), data.get("genre"), data.get("duration"),
                f"★ {rating:.1f}" if rating else "") if x))
            cast = f"\n\nElenco: {data['cast']}" if data.get("cast") else ""
            url = backdrop(data)
            if url:
                self.app.images.load(url, 1280, 720, lambda: True, backdrop_picture.set_paintable)
            code = re.fullmatch(r"(?:https?://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/))?([\w-]{11})",
                                str(data.get("youtube_trailer") or "").strip())
            if code and not trailer.get_visible():
                trailer.set_visible(True)
                trailer.connect("clicked", lambda *_: Gtk.UriLauncher(
                    uri=f"https://www.youtube.com/watch?v={code[1]}").launch(self, None, None))
            if similar and not getattr(page, "similar", None):
                page.similar = Shelf(self, "Títulos semelhantes", similar)
                box.append(page.similar)
            plot.set_label(str(data.get("plot") or data.get("description") or "Sem sinopse.") + cast)
        return page, box, actions, star, fill

    def show_movie(self, item):
        page, _box, actions, star, fill = self._details(item)
        media = media_from(item)

        def buttons():
            while child := actions.get_first_child():
                actions.remove(child)
            position, duration = self.app.store.progress(self.app.owner, "movie", item["id"])
            resume = 30 < position < duration * 0.95
            main = Gtk.Button(label="Continuar" if resume else "Assistir", css_classes=["suggested-action", "pill"])
            main.connect("clicked", lambda *_: self.play([dict(media)], 0))
            actions.append(main)
            if resume:
                again = Gtk.Button(label="Do início", css_classes=["pill"])
                again.connect("clicked", lambda *_: self.play([{**media, "restart": True}], 0))
                actions.append(again)
            actions.append(star)
            seen = ("movie", item["id"]) in self.app.watched
            mark = Gtk.Button(child=Adw.ButtonContent(icon_name="object-select-symbolic",
                                                      label="Assistido" if seen else "Marcar como assistido"),
                              css_classes=["pill"])
            mark.connect("clicked", lambda *_: (self.mark_watched(dict(media), not seen), buttons()))
            actions.append(mark)
        buttons()
        handler = self.player.connect("closed", lambda *_: buttons())
        page.connect("hidden", lambda *_: page.get_parent() is None and self.player.disconnect(handler))
        self.nav.push(page)
        if self.app.account["type"] == "m3u":
            fill({})
            return

        def done(result):
            info, data = result
            media["ext"] = data.get("container_extension") or media.get("ext", "")
            fill(info)
        account = self.app.account
        run_async(self.app.pool, lambda: api.Xtream(account).movie_info(item["id"]), done, lambda _e: fill({}))

    def show_series(self, item):
        page, box, actions, star, fill = self._details(item)
        actions.append(star)
        self.nav.push(page)
        account = self.app.account

        def work():
            if account["type"] == "m3u":
                return {}, self.app.store.episodes(account["id"], item["id"])
            return api.Xtream(account).series_info(item["id"])

        def done(result):
            info, episodes = result
            self.app.info_cache[(account["id"], "series", item["id"])] = info
            owner = self.app.owner
            seasons = sorted({e["season"] for e in episodes})
            if not seasons:
                fill(info)
                box.append(label("Nenhum episódio disponível.", "dim-label"))
                return
            queue = [media_from({**e, "kind": "episode", "parent": item["id"], "logo": e.get("logo") or item.get("logo")},
                                name=f"{item['name']} · T{e['season']}E{e['episode']}", subtitle=e["name"])
                     for e in episodes]
            drop = Gtk.DropDown.new_from_strings([f"Temporada {s}" for s in seasons])
            drop.set_halign(Gtk.Align.START)
            listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])

            main = Gtk.Button(css_classes=["suggested-action", "pill"])
            main.connect("clicked", lambda *_: self.play([dict(m) for m in queue], main.index))
            actions.prepend(main)

            def next_index():
                """Último episódio começado, ou o seguinte a ele se já terminou."""
                latest = self.app.store.last_episode(owner, item["id"])
                for i, e in enumerate(episodes):
                    if e["id"] == latest:
                        position, duration = self.app.store.progress(owner, "episode", latest)
                        return min(i + 1, len(episodes) - 1) if position >= duration * 0.95 else i
                return 0

            def paint_main():
                main.index = next_index()
                e = episodes[main.index]
                begun = self.app.store.last_episode(owner, item["id"])
                main.set_label(f"{'Continuar' if begun else 'Assistir'} T{e['season']}E{e['episode']}")
            drop.set_selected(seasons.index(episodes[next_index()]["season"]))

            def paint(*_):
                listing.remove_all()
                paint_main()
                for i, e in enumerate(episodes):
                    if e["season"] != seasons[drop.get_selected()]:
                        continue
                    position, duration = self.app.store.progress(owner, "episode", e["id"])
                    seen = duration and position >= duration * 0.95
                    details = [e.get("duration"), "Assistido" if seen else
                               f"{position / duration:.0%} assistido" if duration else "", e.get("plot")]
                    row = Adw.ActionRow(title=GLib.markup_escape_text(f"{e['episode']}. {e['name']}"),
                                        subtitle=GLib.markup_escape_text("  ·  ".join(x for x in details if x)),
                                        subtitle_lines=2, activatable=True)
                    row.add_suffix(Gtk.Image(icon_name="object-select-symbolic" if seen else "media-playback-start-symbolic"))
                    row.connect("activated", lambda _r, n=i: self.play([dict(m) for m in queue], n))
                    listing.append(row)
            drop.connect("notify::selected", paint)
            handler = self.player.connect("closed", paint)
            page.connect("hidden", lambda *_: page.get_parent() is None and self.player.disconnect(handler))
            box.append(drop)
            box.append(listing)
            paint()
            fill(info)
        run_async(self.app.pool, work, done, lambda e: (fill({}), self.app.toast(self.explain(e))))

    # Menu
    def show_accounts(self):
        ask_pin(self, "Gerenciar contas.", self._show_accounts)

    def _show_accounts(self):
        dialog = Adw.PreferencesDialog(title="Contas")
        group, page = Adw.PreferencesGroup(), Adw.PreferencesPage()
        page.add(group)
        dialog.add(page)
        for account in list(self.app.accounts.all):
            facts = ["Lista M3U" if account["type"] == "m3u" else "Xtream"]
            if account.get("expires"):
                facts.append("vence em " + time.strftime("%d/%m/%Y", time.localtime(account["expires"])))
            if account.get("max_connections"):
                facts.append(f"{account['max_connections']} tela(s) ao mesmo tempo")
            row = Adw.ActionRow(title=GLib.markup_escape_text(account["name"]), subtitle=" · ".join(facts), activatable=True)
            if account is self.app.account:
                row.add_prefix(Gtk.Image(icon_name="object-select-symbolic"))

            def switch(_r, a=account):
                self.player.close()
                self.app.accounts.select(a["id"])
                dialog.close()
                self.start()
            row.connect("activated", switch)
            row.add_suffix(button("user-trash-symbolic", "Remover", lambda a=account: self._confirm_remove(dialog, a)))
            group.add(row)
        add = Adw.ActionRow(title="Adicionar conta", activatable=True)
        add.add_prefix(Gtk.Image(icon_name="list-add-symbolic"))
        add.connect("activated", lambda *_: (dialog.close(), self.show_login()))
        group.add(add)
        dialog.present(self)

    def _confirm_remove(self, dialog, account):
        ask = Adw.AlertDialog(heading="Remover conta?",
                              body=f"“{account['name']}” sai deste computador, com favoritos e histórico.")
        ask.add_response("cancel", "Cancelar")
        ask.add_response("remove", "Remover")
        ask.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def answered(_d, response):
            if response == "remove":
                self.player.close()
                self.app.accounts.remove(account["id"])
                self.app.store.forget_account(account["id"])
                dialog.close()
                self.start()
        ask.connect("response", answered)
        ask.present(self)

    def show_about(self):
        text = ("Espaço pausa · F tela cheia · M mudo · ←/→ 10 s · ↑/↓ volume\n"
                "Page Up/Down troca de canal ou episódio · L lista e guia · S minha lista · R grava\n"
                "I miniatura · N próximo episódio · Ctrl+F busca · botão direito num cartão abre opções")
        dialog = Adw.AlertDialog(heading=f"{APP_NAME} {VERSION}", body=text)
        dialog.add_response("ok", "Fechar")
        dialog.present(self)

    def _key(self, _c, keyval, _code, modifiers):
        if modifiers & Gdk.ModifierType.CONTROL_MASK:
            if keyval == Gdk.KEY_f and (self.player.mini or not self.player.get_visible()) and self.root_stack.get_visible_child_name() == "browse":
                self.nav.pop_to_tag("browser")
                self.search.grab_focus()
                return True
            return False
        return self.player.get_visible() and not self.player.mini and self.player.key(keyval)

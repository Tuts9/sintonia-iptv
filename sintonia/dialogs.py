"""Perfis, PIN e preferências."""
import hashlib
import hmac
import os
import uuid

from gi.repository import Adw, GLib, Gtk

from .widgets import label

LANGUAGES = [("", "Padrão do vídeo"), ("por,pt,pt-BR,pob", "Português"), ("eng,en", "Inglês"),
             ("spa,es", "Espanhol"), ("jpn,ja", "Japonês")]
SUBTITLES = [("auto", "Padrão do vídeo"), ("no", "Desligadas"), *LANGUAGES[1:]]
SIZES = [(0.75, "Pequena"), (1.0, "Normal"), (1.35, "Grande"), (1.7, "Muito grande")]


def _hash(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def set_pin(app, pin):
    if pin:
        salt = os.urandom(16).hex()
        app.set_pref("pin", {"salt": salt, "hash": _hash(pin, salt)})
    else:
        app.set_pref("pin", None)


def ask_pin(window, reason, granted):
    """Chama granted() se não houver PIN ou depois que o PIN certo for digitado."""
    saved = window.app.pref("pin")
    if not saved:
        granted()
        return
    entry = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True)
    dialog = Adw.AlertDialog(heading="Digite o PIN", body=reason, extra_child=entry)
    dialog.add_response("cancel", "Cancelar")
    dialog.add_response("ok", "Continuar")
    dialog.set_default_response("ok")
    dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

    def answered(_d, response):
        if response != "ok":
            return
        if hmac.compare_digest(_hash(entry.get_text(), saved["salt"]), saved["hash"]):
            granted()
        else:
            window.app.toast("PIN incorreto.")
    dialog.connect("response", answered)
    dialog.present(window)
    entry.grab_focus()


class ProfilesPage(Adw.Bin):
    """"Quem está assistindo?" """

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.view = Adw.ToolbarView()
        self.view.add_top_bar(Adw.HeaderBar(show_title=False))
        self.set_child(self.view)
        self.refresh()

    def refresh(self):
        app = self.window.app
        row = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, halign=Gtk.Align.CENTER, max_children_per_line=min(5, len(app.profiles) + 1),
                          column_spacing=18, row_spacing=18, homogeneous=True)
        for profile in app.profiles:
            row.append(self._tile(Adw.Avatar(size=112, text=profile["name"], show_initials=True), profile["name"],
                                  "Infantil" if profile["kids"] else "", lambda p=profile: self.window.choose_profile(p)))
        add = Adw.Avatar(size=112, icon_name="list-add-symbolic")
        row.append(self._tile(add, "Novo perfil", "", self._new))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=36, valign=Gtk.Align.CENTER, margin_bottom=60)
        box.append(Gtk.Label(label="Quem está assistindo?", css_classes=["title-1"]))
        box.append(row)
        self.view.set_content(box)

    @staticmethod
    def _tile(avatar, name, note, clicked):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for w in (avatar, Gtk.Label(label=name, css_classes=["heading"], ellipsize=3, max_width_chars=14),
                  Gtk.Label(label=note, css_classes=["caption", "dim-label"])):
            box.append(w)
        tile = Gtk.Button(child=box, css_classes=["flat", "profile"])
        tile.connect("clicked", lambda *_: clicked())
        return tile

    def _new(self):
        ask_pin(self.window, "Criar perfis exige o PIN.", lambda: edit_profile(self.window, None, self.refresh))


def edit_profile(window, profile, done):
    app = window.app
    name = Adw.EntryRow(title="Nome", text=profile["name"] if profile else "")
    kids = Adw.SwitchRow(title="Perfil infantil", subtitle="Mostra só categorias infantis, reconhecidas pelo nome",
                         active=bool(profile and profile["kids"]))
    group = Adw.PreferencesGroup()
    group.add(name)
    group.add(kids)
    dialog = Adw.AlertDialog(heading="Editar perfil" if profile else "Novo perfil", extra_child=group)
    dialog.add_response("cancel", "Cancelar")
    if profile and profile["id"]:
        dialog.add_response("delete", "Excluir")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.add_response("save", "Salvar")
    dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

    def answered(_d, response):
        if response == "save" and name.get_text().strip():
            data = {"name": name.get_text().strip()[:30], "kids": kids.get_active()}
            if profile:
                profile.update(data)
            else:
                app.profiles.append({"id": uuid.uuid4().hex[:8], **data})
            app.save_settings()
            app.apply_profile()
            done()
        elif response == "delete":
            _confirm_delete(window, profile, done)
    dialog.connect("response", answered)
    dialog.present(window)


def _confirm_delete(window, profile, done):
    ask = Adw.AlertDialog(heading="Excluir perfil?", body=f"A lista e o histórico de “{profile['name']}” serão apagados.")
    ask.add_response("cancel", "Cancelar")
    ask.add_response("delete", "Excluir")
    ask.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

    def answered(_d, response):
        if response == "delete":
            window.app.delete_profile(profile)
            done()
    ask.connect("response", answered)
    ask.present(window)


def show_preferences(window):
    app = window.app
    dialog = Adw.PreferencesDialog(title="Preferências")
    page = Adw.PreferencesPage()
    dialog.add(page)

    def group(title, description=""):
        g = Adw.PreferencesGroup(title=title, description=description)
        page.add(g)
        return g

    def switch(where, key, default, title, subtitle="", changed=None):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=app.pref(key, default))

        def toggled(*_):
            app.set_pref(key, row.get_active())
            if changed:
                changed()
        row.connect("notify::active", toggled)
        where.add(row)
        return row

    def combo(where, key, default, title, options):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([o[1] for o in options]))
        values = [o[0] for o in options]
        row.set_selected(values.index(app.pref(key, default)) if app.pref(key, default) in values else 0)
        row.connect("notify::selected", lambda r, _p: app.set_pref(key, values[r.get_selected()]))
        where.add(row)

    g = group("Reprodução")
    switch(g, "autoplay", True, "Próximo episódio automático", "Com contagem regressiva nos segundos finais")
    switch(g, "still_there", True, "Perguntar se ainda está assistindo", "Depois de três episódios seguidos sem interação")
    switch(g, "mini_on_back", False, "Continuar em miniatura ao voltar", "O vídeo segue num canto enquanto você navega")
    g = group("Áudio e legendas", "Vale para os próximos vídeos.")
    combo(g, "audio_lang", "", "Idioma do áudio", LANGUAGES)
    combo(g, "sub_lang", "auto", "Legendas", SUBTITLES)
    combo(g, "sub_scale", 1.0, "Tamanho da legenda", SIZES)

    g = group("Controle parental", "Usa os nomes das categorias do provedor. É uma barreira para crianças, "
                                   "não uma proteção contra quem mexe no computador.")
    pin_row = Adw.ActionRow(activatable=True)

    def paint():
        has = bool(app.pref("pin"))
        pin_row.set_title("Alterar ou remover PIN" if has else "Criar PIN")
        pin_row.set_subtitle("Pedido para sair do perfil infantil e abrir estas preferências" if has else "")
    pin_row.connect("activated", lambda *_: _change_pin(window, paint))
    paint()
    g.add(pin_row)
    switch(g, "hide_adult", False, "Esconder conteúdo adulto", "Some das listas, da busca e do histórico",
           lambda: (app.apply_profile(), window.show_section(window.section)))

    g = group("Perfis")
    rows = []

    def paint_profiles():
        for row in rows:
            g.remove(row)
        rows.clear()
        for profile in app.profiles:
            row = Adw.ActionRow(title=GLib.markup_escape_text(profile["name"]),
                                subtitle="Infantil" if profile["kids"] else "", activatable=True)
            row.add_prefix(Adw.Avatar(size=32, text=profile["name"], show_initials=True))
            row.add_suffix(Gtk.Image(icon_name="document-edit-symbolic"))
            row.connect("activated", lambda _r, p=profile: edit_profile(window, p, changed))
            g.add(row)
            rows.append(row)
        add = Adw.ActionRow(title="Novo perfil", activatable=True)
        add.add_prefix(Gtk.Image(icon_name="list-add-symbolic"))
        add.connect("activated", lambda *_: edit_profile(window, None, changed))
        g.add(add)
        rows.append(add)

    def changed():
        paint_profiles()
        window.profile_changed()
    paint_profiles()
    dialog.present(window)
    return dialog


def _change_pin(window, done):
    first = Adw.PasswordEntryRow(title="Novo PIN (4 a 8 números)")
    second = Adw.PasswordEntryRow(title="Repita o PIN")
    group = Adw.PreferencesGroup()
    group.add(first)
    group.add(second)
    dialog = Adw.AlertDialog(heading="PIN", extra_child=group)
    dialog.add_response("cancel", "Cancelar")
    if window.app.pref("pin"):
        dialog.add_response("remove", "Remover PIN")
    dialog.add_response("save", "Salvar")
    dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

    def answered(_d, response):
        pin = first.get_text()
        if response == "save":
            if not (pin.isdecimal() and 4 <= len(pin) <= 8) or pin != second.get_text():
                window.app.toast("Os PINs precisam ser iguais e ter de 4 a 8 números.")
                return
            set_pin(window.app, pin)
            window.app.toast("PIN salvo.")
        elif response == "remove":
            set_pin(window.app, None)
            window.app.toast("PIN removido.")
        done()
    dialog.connect("response", answered)
    dialog.present(window)

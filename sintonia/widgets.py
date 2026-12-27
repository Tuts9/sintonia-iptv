"""Peças reaproveitadas pela janela e pelo player."""
from gi.repository import Gio, GLib, GObject, Gtk, Pango


class Entry(GObject.Object):
    def __init__(self, data):
        super().__init__()
        self.data = data


class Rows(GObject.Object, Gio.ListModel):
    """Lista que só cria objetos GTK para o que aparece na tela; aguenta catálogos enormes."""

    def __init__(self, rows=()):
        super().__init__()
        self.rows = list(rows)
        self.cache = {}

    def do_get_item_type(self):
        return Entry.__gtype__

    def do_get_n_items(self):
        return len(self.rows)

    def do_get_item(self, position):
        if position >= len(self.rows):
            return None
        if position not in self.cache:
            self.cache[position] = Entry(self.rows[position])
        return self.cache[position]


def button(icon, tooltip, callback, *classes):
    b = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER,
                   css_classes=["flat", "circular", *classes])
    b.connect("clicked", lambda *_: callback())
    return b


def label(text="", *classes, wrap=False, **props):
    w = Gtk.Label(label=text, xalign=0, css_classes=list(classes), **props)
    if wrap:
        w.set_wrap(True)
        w.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        w.set_ellipsize(Pango.EllipsizeMode.END)
    return w


def clock(seconds):
    seconds = max(0, int(seconds or 0))
    h, m, s = seconds // 3600, seconds // 60 % 60, seconds % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def on_main(function, *args):
    """Executa na thread da interface, à frente do desenho.

    Na prioridade padrão do idle_add, em máquinas lentas o vídeo redesenha sem parar e o aviso nunca chegaria.
    """
    GLib.idle_add(function, *args, priority=GLib.PRIORITY_DEFAULT)


def run_async(pool, work, done, failed):
    """Executa work() fora da interface e devolve o resultado nela."""
    def job():
        try:
            result = work()
        except Exception as e:
            on_main(lambda error=e: failed(error) and False)  # o Python apaga "e" ao sair do except
        else:
            on_main(lambda: done(result) and False)
    pool.submit(job)


class Thumb(Gtk.Overlay):
    """Imagem de tamanho fixo, com a inicial do nome enquanto não há capa."""

    def __init__(self, images, width, height):
        super().__init__(halign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN, css_classes=["thumb"])
        self.images, self.w, self.h, self.url = images, width, height, None
        self.letter = Gtk.Label(css_classes=["thumb-letter"], width_request=width, height_request=height)
        self.picture = Gtk.Picture(can_shrink=True)
        self.set_child(self.letter)
        self.add_overlay(self.picture)

    def show(self, url, name, cover):
        self.url = url
        self.picture.set_paintable(None)
        self.picture.set_content_fit(Gtk.ContentFit.COVER if cover else Gtk.ContentFit.CONTAIN)
        self.letter.set_label((name.strip() or "?")[0].upper())
        if url:
            scale = max(1, self.get_scale_factor())
            self.images.load(url, self.w * scale, self.h * scale, lambda: self.url == url, self._ready)

    def _ready(self, texture):
        self.picture.set_paintable(texture)
        self.letter.set_label("")

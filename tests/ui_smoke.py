"""Abre o app de verdade contra o provedor de mentira, percorre as telas e salva capturas da própria janela."""
import faulthandler
import os
import sys
import tempfile
import threading
from pathlib import Path

faulthandler.enable()
faulthandler.dump_traceback_later(100, exit=True)  # mostra onde travou
OUT, VIDEO = Path(sys.argv[1]), (sys.argv[2] if len(sys.argv) > 2 else None)
temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(XDG_DATA_HOME=temp.name + "/d", XDG_CACHE_HOME=temp.name + "/c", SINTONIA_SEM_CHAVEIRO="1")
sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import gi
for n, v in (("Gtk", "4.0"), ("Adw", "1"), ("Gdk", "4.0"), ("GdkPixbuf", "2.0")):
    gi.require_version(n, v)
from gi.repository import Gio, GLib, Gtk
import mock_server
from sintonia.app import App

server = mock_server.serve(video=VIDEO)
threading.Thread(target=server.serve_forever, daemon=True).start()
app = App()
app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
failures = []
sys.excepthook = lambda t, e, tb: (failures.append(repr(e)), sys.__excepthook__(t, e, tb))


def shot(name):
    w = app.window
    paintable = Gtk.WidgetPaintable(widget=w)
    snap = Gtk.Snapshot()
    paintable.snapshot(snap, w.get_width(), w.get_height())
    node = snap.to_node()
    if not node:  # a janela ainda não tinha desenhado este quadro
        print("sem captura:", name)
        return
    w.get_native().get_renderer().render_texture(node, None).save_to_png(str(OUT / f"{name}.png"))


def check(ok, what):
    print("ok  " if ok else "FALHOU", what)
    if not ok:
        failures.append(what)


def script():
    w = app.window
    yield 800
    shot("1-login")
    w.f_server.set_text(f"http://127.0.0.1:{server.server_port}")
    w.f_user.set_text("u"); w.f_pass.set_text("errada"); w._login()
    yield 1200
    check(w.login_error.get_visible(), "senha errada mostra erro")
    w.f_pass.set_text("teste"); w._login()
    yield 6000
    w.tabs["live"].set_active(True)
    yield 900
    check(len(w.rows) == 2000, "2000 canais")
    check(len(app.images.memory) > 0, "logos carregados")
    shot("2-canais")
    w.tabs["movie"].set_active(True)
    yield 1200
    check(len(w.rows) == 60000, "60000 filmes")
    w.app.toggle_favorite("movie", "1")
    w.search.set_text("coracao 4242")
    yield 1000
    check(0 < len(w.rows) < 100, "busca sem acento")
    shot("3-busca")
    w.activate_item(w.rows, 0)
    yield 1200
    shot("4-filme")
    w.nav.pop_to_tag("browser")
    w.tabs["series"].set_active(True)
    yield 800
    w.activate_item(w.rows, 0)
    yield 1200
    shot("5-serie")
    w.nav.pop_to_tag("browser")
    w.tabs["live"].set_active(True)
    yield 800
    w.activate_item(w.rows, 0)
    yield 3500
    p = w.player
    check(bool(p.guide), "guia carregado")
    if VIDEO:
        check(p.video.loaded and (p.video.state.get("time-pos") or 0) > 0.5, "canal tocando")
        check(bool(p.video.state.get("video-params")), "vídeo decodificado")
    p.toggle_side(); p.side_pages.set_visible_child_name("guide")
    yield 800
    shot("6-player")
    p.toggle_side(); p.step(1)
    yield 2000
    check(p.media["id"] == "2", "próximo canal")
    if VIDEO:
        p.close()
        yield 500
        w.play([{"kind": "movie", "id": "7", "name": "Filme 7", "ext": "mp4"}], 0)
        yield 2500
        p.video.seek(40, "absolute")
        yield 2000
        check((p.video.state.get("time-pos") or 0) > 39, "avançar no filme")
        shot("7-filme-tocando")
        p.close()
        check(app.store.progress(app.account["id"], "movie", "7")[0] > 39, "progresso salvo")
        w.play([{"kind": "movie", "id": "7", "name": "Filme 7", "ext": "mp4"}], 0)
        yield 2500
        check((p.video.state.get("time-pos") or 0) > 34, "retoma de onde parou")
    p.close()
    w.tabs["home"].set_active(True)
    yield 800
    shot("8-inicio")
    w.show_accounts()
    yield 800
    shot("9-contas")


def run(steps):
    try:
        delay = next(steps)
    except StopIteration:
        app.quit()
    except Exception as e:
        failures.append(repr(e))
        sys.__excepthook__(type(e), e, e.__traceback__)
        app.quit()
    else:
        GLib.timeout_add(delay, lambda: run(steps) and False)


app.connect_after("activate", lambda *_: run(script()))
app.run([])
print("FALHAS:", failures if failures else "nenhuma")
sys.exit(bool(failures))

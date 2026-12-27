"""Segundo roteiro: gravação, replay, queda de sinal, próximo episódio e faixas. Uso: PASTA VIDEO [recursos]"""
import faulthandler
import os
import sys
import tempfile
import threading
from pathlib import Path

faulthandler.enable()
faulthandler.dump_traceback_later(100, exit=True)  # mostra onde travou
OUT, VIDEO = Path(sys.argv[1]), sys.argv[2]
temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
T = Path(temp.name)
(T / "cfg").mkdir()
(T / "videos").mkdir()
os.environ.update(XDG_DATA_HOME=f"{T}/d", XDG_CACHE_HOME=f"{T}/c", XDG_CONFIG_HOME=f"{T}/cfg", SINTONIA_SEM_CHAVEIRO="1")
sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import gi
for n, v in (("Gtk", "4.0"), ("Adw", "1"), ("Gdk", "4.0"), ("GdkPixbuf", "2.0")):
    gi.require_version(n, v)
from gi.repository import Gio, GLib, Gtk
import mock_server
from sintonia import api, player
from sintonia.app import App
from sintonia.store import Accounts

player.recordings_folder = lambda: T / "videos/Sintonia"
server = mock_server.serve(video=VIDEO)
threading.Thread(target=server.serve_forever, daemon=True).start()
account = {"name": "t", **api.normalize_login(f"http://127.0.0.1:{server.server_port}", "u", "teste")}
(T / "d/sintonia").mkdir(parents=True)
Accounts(T / "d/sintonia", keyring=False).add(account)
app = App()
app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
failures = []
sys.excepthook = lambda t, e, tb: (failures.append(repr(e)), sys.__excepthook__(t, e, tb))


def check(ok, what):
    print("ok  " if ok else "FALHOU", what, flush=True)
    if not ok:
        failures.append(what)


def until(cond, limit=10000):
    waited = 0
    while not cond() and waited < limit:
        yield 100
        waited += 100


def script():
    w, p = app.window, app.window.player
    pos = lambda: p.video.state.get("time-pos") or 0
    playing = lambda: p.video.loaded and pos() > 0.3
    yield from until(lambda: not w.syncing and app.store.has_items(app.account["id"]))
    live = [{"kind": "live", "id": "1", "name": "Canal 1/HD", "archive": 3}, {"kind": "live", "id": "2", "name": "Canal 2"}]
    w.play(live, 0)
    yield from until(lambda: playing() and p.guide)
    # O sistema lembra o mudo; o próximo vídeo precisa sair com som mesmo assim.
    has_sound = p.video.mpv.current_ao != "null"
    if has_sound:
        p.video.mpv.ao_mute = True
    yield 1500
    p.step(1)
    yield 500
    yield from until(playing)
    yield 800
    if has_sound:
        check(p.video.mpv.ao_mute is False and p.video.mpv.ao_volume > 99, "som ligado apesar do mudo lembrado")
    else:
        print("pulado: som ligado apesar do mudo lembrado (máquina sem saída de som)")
    p.step(-1)
    yield 500
    yield from until(lambda: playing() and p.guide)
    p.toggle_record()
    yield 3000
    p.toggle_record()
    yield 500
    files = list((T / "videos/Sintonia").glob("*.mkv"))
    check(len(files) == 1 and files[0].stat().st_size > 50000, f"gravação salva ({files and files[0].stat().st_size} bytes)")
    if files:
        import mpv
        m = mpv.MPV(vo="null", ao="null", pause=True)
        m.play(str(files[0]))
        yield from until(lambda: m.duration, 3000)
        check((m.duration or 0) > 1 and m.width == 640, f"gravação abre ({m.duration} s)")
        m.terminate()
    p._options_popup(p.options)
    p.options.popup()
    yield 500
    check(any(t["type"] == "audio" for t in p.video.state.get("track-list") or []), "faixa de áudio listada")
    p.options.popdown()

    row = next(r for i in range(20) if (r := p.guide_list.get_row_at_index(i)) and r.get_activatable())
    p.toggle_side()
    p._guide_activated(None, row)
    yield from until(playing)
    check(p.media["kind"] == "catchup" and playing(), "replay toca")
    check(any("/timeshift/" in r for r in mock_server.REQUESTS), "replay usou /timeshift/")

    saved, mock_server.VIDEO = mock_server.VIDEO, None
    p.open(live, 1)
    yield from until(lambda: p.retries > 0)
    check(p.message.get_visible() and "Reconectando" in p.message.get_label(), "queda mostra reconexão")
    mock_server.VIDEO = saved
    yield from until(lambda: playing() and not p.message.get_visible())
    check(playing() and not p.message.get_visible(), "voltou sozinho")

    eps = [{"kind": "episode", "id": str(100 + n), "name": f"E{n}", "ext": "mp4", "parent": "1"} for n in (1, 2)]
    w.play(eps, 0)
    yield from until(playing)
    p.video.seek(88, "absolute")
    yield from until(lambda: p.media["id"] == "102" and playing())
    check(p.media["id"] == "102" and playing(), "próximo episódio automático")
    p.toggle_pause()
    yield 400
    a = pos()
    yield 700
    check(abs(pos() - a) < 0.1, "pausa")
    p.toggle_fullscreen()
    yield 1000
    check(w.is_fullscreen(), "tela cheia")
    p.close()
    yield 700
    check(not w.is_fullscreen() and not p.get_visible(), "voltar ao catálogo")


def shot(name):
    w = app.window
    snap = Gtk.Snapshot()
    Gtk.WidgetPaintable(widget=w).snapshot(snap, w.get_width(), w.get_height())
    node = snap.to_node()
    if not node:  # a janela ainda não tinha desenhado este quadro
        print("sem captura:", name)
        return
    w.get_native().get_renderer().render_texture(node, None).save_to_png(str(OUT / f"{name}.png"))


def features():
    from sintonia import dialogs
    w, p, store = app.window, app.window.player, app.store
    pos = lambda: p.video.state.get("time-pos") or 0
    playing = lambda: p.video.loaded and pos() > 0.3
    yield from until(lambda: not w.syncing and store.has_items(app.account["id"]))
    owner = app.owner
    for item_id in ("7", "8"):
        store.save_progress(owner, {"kind": "movie", "id": item_id, "name": f"Coração Valente {item_id}",
                                    "logo": store.item(app.account["id"], "movie", item_id)["logo"]}, 400, 1000)
    app.toggle_favorite("series", "3")
    w.reload()
    yield 1800
    box = w.home.get_child().get_child()
    names = []
    child = box.get_first_child()
    while child:
        names.append(type(child).__name__)
        child = child.get_next_sibling()
    check(names[0] == "Hero" and names.count("Shelf") >= 6, f"início com banner e {names.count('Shelf')} fileiras")
    shot("n1-inicio")
    w.surprise()
    yield 1200
    check(w.nav.get_visible_page().get_tag() != "browser", "surpreenda-me abre detalhes")
    w.nav.pop_to_tag("browser")
    w.show_movie(store.item(app.account["id"], "movie", "7"))
    yield 1500
    shot("n2-detalhes")
    check(bool(w.nav.get_visible_page().similar), "títulos semelhantes")
    w.mark_watched({"kind": "movie", "id": "9", "name": "x"}, True)
    check(("movie", "9") in app.watched, "marcar assistido")

    eps = [{"kind": "episode", "id": str(100 + n), "name": f"E{n}", "ext": "mp4", "parent": "1"} for n in range(1, 6)]
    # A contagem só aparece em vídeos com mais de 2 min; o de teste tem 90 s.
    real_update = p._update_extras
    p._update_extras = lambda position, duration: real_update(position + 60, duration + 60)
    w.play(eps, 0)
    yield from until(playing)
    p.video.seek(70, "absolute")
    yield from until(lambda: p.next_card.get_visible())
    check("Próximo episódio em" in p.next_label.get_label(), "contagem do próximo episódio")
    p.wake()
    yield 300
    shot("n3-proximo")
    p._refuse_next()
    yield 700
    check(not p.next_card.get_visible(), "cancelar próximo")
    p.next_cancelled = False
    p._accept_next()
    yield from until(lambda: p.media["id"] == "102" and playing())
    check(p.media["id"] == "102" and store.progress(owner, "episode", "101")[0] > 85, "assistir agora conclui o anterior")

    p.set_mini(True)
    yield 900
    before = pos()
    yield 700
    check(pos() > before and p.get_width() == 400 and w.root_stack.get_visible(), "miniatura segue tocando")
    shot("n4-miniatura")
    p.set_mini(False)
    yield 400
    check(p.get_width() > 1000 and playing(), "volta da miniatura")

    p.unattended = 2
    p.video.seek(88, "absolute")
    yield from until(lambda: p.asking)
    check(p.asking and p.media["id"] == "102", "pergunta se ainda está assistindo")
    check(store.progress(owner, "episode", "102")[0] > 85, "fim do episódio conta como assistido")
    p._accept_next()
    yield from until(lambda: p.media["id"] == "103" and playing())
    check(playing(), "continuar após a pergunta")

    srt = T / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:01:20,000\nLegenda de teste\n")
    check(p.video.add_subtitle(str(srt)), "legenda externa")
    p._options_popup(p.options)
    p.options.popup()
    yield 700
    shot("n5-opcoes")
    p.options.popdown()
    p._set_sleep(15)
    watched = pos()  # o episódio 103 só conta como visto depois de 5 s, o que ocorre em máquinas lentas
    p.sleep_at = 1
    yield 1200
    check(not p.media and not p.get_visible(), "timer para dormir")
    check(store.last_episode(owner, "1") == ("103" if watched > 5 else "102"), "último episódio da série")

    app.toggle_reminder({"kind": "live", "id": "1", "name": "Canal 1"}, {"start": 1, "title": "Jogo"})
    app._check_reminders()
    check(app.settings["reminders"] == [], "lembrete vencido é limpo")

    app.profiles.append({"id": "kid", "name": "Crianças", "kids": True})
    w.show_profiles()
    yield 700
    shot("n6-perfis")
    w.choose_profile(app.profiles[1])
    yield 1500
    w.tabs["movie"].set_active(True)
    yield 700
    check(w.rows and all(r["cat"] == "5" for r in w.rows), "perfil infantil só vê infantil")
    check(not app.favorites, "lista do perfil é separada")
    shot("n7-infantil")
    dialogs.set_pin(app, "1234")
    granted = []
    dialogs.ask_pin(w, "teste", lambda: granted.append(1))
    check(not granted, "PIN é exigido")
    yield 500
    w.get_visible_dialog().force_close()
    dialogs.set_pin(app, None)
    w.choose_profile(app.profiles[0])
    app.set_pref("hide_adult", True)
    app.apply_profile()
    w.tabs["movie"].set_active(True)
    yield 900
    check(w.rows and not any(r["cat"] == "4" for r in w.rows), "adulto escondido")
    dialogs.show_preferences(w)
    yield 900
    shot("n8-preferencias")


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


app.connect_after("activate", lambda *_: run(features() if "recursos" in sys.argv else script()))
app.run([])
print("FALHAS:", failures or "nenhuma")
sys.exit(bool(failures))

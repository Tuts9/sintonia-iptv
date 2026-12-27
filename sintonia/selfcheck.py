"""`sintonia --verificar VIDEO`: abre uma janela, toca o arquivo e diz se o vídeo funciona nesta máquina."""
import faulthandler
import sys
import tempfile
import traceback
from pathlib import Path

REPORT = Path(tempfile.gettempdir()) / "sintonia-verificar.txt"
STUCK = 60  # segundos até registrar onde o programa parou


def run(path):
    # No Windows o programa não tem console e um erro abriria uma janela à espera de clique:
    # por isso tudo vai para um arquivo, linha a linha.
    with open(REPORT, "w", encoding="utf-8", buffering=1) as report:
        def note(text):
            report.write(text + "\n")
            if sys.stdout:
                print(text)

        faulthandler.enable(report)
        faulthandler.dump_traceback_later(STUCK, exit=True, file=report)
        sys.excepthook = lambda *error: note("FALHOU: " + "".join(traceback.format_exception(*error)))
        try:
            return _play(path, note)
        except Exception:
            note("FALHOU: " + traceback.format_exc())
            return 1
        finally:
            faulthandler.cancel_dump_traceback_later()
            faulthandler.disable()


def _play(path, note):
    from gi.repository import Adw, Gio, GLib, Gtk

    from .video import Video
    note(f"gtk {Gtk.get_major_version()}.{Gtk.get_minor_version()}")
    code = [1]
    app = Adw.Application(application_id="br.sintonia.Verificar", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def start(_app):
        window, video = Adw.ApplicationWindow(application=app, default_width=640, default_height=400), Video()
        icon = Gtk.Image(file=str(Path(__file__).with_name("sintonia.svg")))
        note(f"icone svg: {'ok' if icon.get_paintable() else 'FALHOU'}")
        window.set_content(video)
        window.present()
        note(f"janela: ok ({type(window.get_renderer()).__name__})")
        video.play(path, 0, "teste")
        note("pedido de reprodução: ok")
        waited = [0]

        def look():
            waited[0] += 1
            state = video.state
            playing = (state.get("time-pos") or 0) > 1 and state.get("video-params")
            if not playing and waited[0] < 60 and not video.problem:
                return True
            code[0] = 0 if playing else 1
            note(f"video: {'ok' if playing else 'FALHOU ' + (video.problem or 'não avançou')}")
            app.quit()
            return False
        GLib.timeout_add(500, look)
    app.connect("activate", start)
    app.run([])
    note("fim")
    return code[0]

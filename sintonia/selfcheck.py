"""`sintonia --verificar VIDEO`: abre uma janela, toca o arquivo e diz se o vídeo funciona nesta máquina."""
import sys
import tempfile
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from .video import Video


def run(path):
    lines, code = [], [1]
    app = Adw.Application(application_id="br.sintonia.Verificar", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def start(_app):
        window, video = Adw.ApplicationWindow(application=app, default_width=640, default_height=400), Video()
        icon = Gtk.Image(file=str(Path(__file__).with_name("sintonia.svg")))
        lines.append(f"icone svg: {'ok' if icon.get_paintable() else 'FALHOU'}")
        window.set_content(video)
        window.present()
        video.play(path, 0, "teste")
        waited = [0]

        def look():
            waited[0] += 1
            state = video.state
            playing = (state.get("time-pos") or 0) > 1 and state.get("video-params")
            if not playing and waited[0] < 60 and not video.problem:
                return True
            code[0] = 0 if playing else 1
            lines.append(f"video: {'ok' if playing else 'FALHOU ' + (video.problem or 'não avançou')}")
            app.quit()
            return False
        GLib.timeout_add(500, look)
    app.connect("activate", start)
    app.run([])
    report = "\n".join(lines) + "\n"
    # No Windows o programa não tem console, então o resultado também vai para um arquivo.
    (Path(tempfile.gettempdir()) / "sintonia-verificar.txt").write_text(report, encoding="utf-8")
    if sys.stdout:
        print(report)
    return code[0]

"""mpv desenhando dentro de um widget GTK4, via API de renderização OpenGL."""
import ctypes
import locale
import sys

from gi.repository import GLib, GObject, Gtk

from .widgets import on_main

GL_DRAW_FRAMEBUFFER_BINDING = 0x8CA6
MISSING = ("O motor de vídeo não foi encontrado. Reinstale o Sintonia." if sys.platform == "win32" else
           "O mpv não está instalado. Rode:\nsudo apt install python3-mpv")


def _library(name):
    try:
        return ctypes.CDLL(name)
    except OSError:
        return None


class _GL:
    """Resolve funções OpenGL no contexto atual, seja ele EGL, GLX ou WGL."""

    def __init__(self):
        self.resolver = self.fallback = None
        if sys.platform == "win32":
            self._windows()
            return
        egl, glx = _library("libEGL.so.1"), _library("libGL.so.1")
        if egl:
            egl.eglGetCurrentContext.restype = ctypes.c_void_p
            if egl.eglGetCurrentContext():
                self.resolver = egl.eglGetProcAddress
        if not self.resolver and glx:
            self.resolver = glx.glXGetProcAddressARB
        if self.resolver:
            self.resolver.restype, self.resolver.argtypes = ctypes.c_void_p, [ctypes.c_char_p]

    def _windows(self):
        egl, gl = _library("libEGL.dll"), ctypes.WinDLL("opengl32")
        if egl:
            egl.eglGetCurrentContext.restype = ctypes.c_void_p
        if egl and egl.eglGetCurrentContext():
            self.resolver = egl.eglGetProcAddress
        else:
            self.resolver = gl.wglGetProcAddress
            # wglGetProcAddress não conhece as funções do OpenGL 1.1: essas saem direto da DLL.
            kernel = ctypes.WinDLL("kernel32")
            find = kernel.GetProcAddress
            find.restype, find.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_char_p]
            self.fallback = lambda name: find(gl._handle, name)
        self.resolver.restype, self.resolver.argtypes = ctypes.c_void_p, [ctypes.c_char_p]

    def address(self, _ctx, name):
        found = self.resolver(name) if self.resolver else None
        if found in (None, 0, 1, 2, 3, 2 ** 64 - 1) and self.fallback:  # valores de erro do WGL
            found = self.fallback(name)
        return found or 0


class Video(Gtk.GLArea):
    __gsignals__ = {
        "ended": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),  # True = terminou por erro
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "unavailable": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }
    OBSERVED = ("time-pos", "duration", "pause", "paused-for-cache", "core-idle", "track-list",
                "seekable", "video-params", "eof-reached", "chapter-list", "chapter")

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True)
        self.set_auto_render(False)
        self.set_has_depth_buffer(False)
        self.mpv = self.ctx = self.pending = None
        self.state = {}
        self.loaded = False
        self.problem = ""
        self.connect("realize", self._realize)
        self.connect("unrealize", self._unrealize)
        self.connect("render", self._render)

    def _realize(self, _):
        try:
            # libmpv exige ponto decimal; o GTK muda isso ao carregar o idioma do sistema.
            locale.setlocale(locale.LC_NUMERIC, "C")
            import mpv
        except (ImportError, OSError):
            self._fail(MISSING)
            return
        self.make_current()
        if self.get_error():
            self._fail("Não consegui iniciar o OpenGL nesta máquina.")
            return
        self.mpv = mpv.MPV(vo="libmpv", hwdec="auto-safe", ytdl=False, config=False, load_scripts=False,
                           osc=False, input_default_bindings=False, terminal=False, idle="yes",
                           cache="yes", demuxer_max_bytes="150MiB", network_timeout=20,
                           audio_client_name="Sintonia",
                           # Sem saída de som, o mpv trataria o fim do vídeo como erro.
                           audio_fallback_to_null="yes", sub_auto="no", audio_file_auto="no")
        self.gl = _GL()
        self.proc = mpv.MpvGlGetProcAddressFn(self.gl.address)
        self.ctx = mpv.MpvRenderContext(self.mpv, "opengl",
                                        opengl_init_params={"get_proc_address": self.proc})
        self.ctx.update_cb = lambda: GLib.idle_add(self._update, priority=GLib.PRIORITY_HIGH_IDLE)
        address = self.gl.address(None, b"glGetIntegerv")
        self.get_integer = ctypes.CFUNCTYPE(None, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))(address)
        for name in self.OBSERVED:
            self.mpv.observe_property(name, self._observed)
        self.mpv.event_callback("end-file")(self._end_file)
        self.mpv.event_callback("file-loaded")(lambda _e: on_main(self._file_loaded))
        self.mpv.event_callback("audio-reconfig")(lambda _e: on_main(self._audible))
        if self.pending:
            args, self.pending = self.pending, None
            self.play(*args)

    def _fail(self, text):
        self.problem = text
        self.emit("unavailable", text)

    def _unrealize(self, _):
        player, ctx, self.mpv, self.ctx = self.mpv, self.ctx, None, None
        if ctx:
            self.make_current()
            ctx.free()
        if player:
            player.terminate()

    def _update(self):
        if self.ctx and self.ctx.update():
            self.queue_render()
        return False

    def _render(self, *_):
        if not self.ctx:
            return False
        fbo = ctypes.c_int()
        self.get_integer(GL_DRAW_FRAMEBUFFER_BINDING, ctypes.byref(fbo))
        scale = self.get_scale_factor()
        self.ctx.render(flip_y=True, opengl_fbo={"w": self.get_width() * scale,
                                                 "h": self.get_height() * scale, "fbo": fbo.value})
        return True

    # Os callbacks do mpv chegam em outra thread; tudo passa por on_main antes de tocar no GTK.
    def _observed(self, name, value):
        if name == "duration" and value is None:
            return  # o mpv a apaga ao terminar, antes de o player registrar o vídeo como assistido
        self.state[name] = value
        if name != "time-pos":
            on_main(self._changed)

    def _changed(self):
        if self.mpv:
            self.emit("changed")
        return False

    def _end_file(self, event):
        data = getattr(event, "data", None)
        reason = getattr(data, "reason", None)
        reason = getattr(reason, "value", reason)
        if reason in (0, 4):  # 0 = fim do arquivo, 4 = erro; os demais são trocas pedidas por nós
            on_main(self._ended, reason == 4)

    def _ended(self, error):
        self.loaded = False
        if self.mpv:
            self.emit("ended", error)
        return False

    def _file_loaded(self):
        self.loaded = True
        self._changed()
        return False

    def _audible(self):
        """O PipeWire lembra um "mudo" por categoria (Movie) e o reaplica a cada abertura do som.

        Isso deixaria o app em silêncio sem nenhum sinal na tela; quem manda é o volume do player.
        """
        if self.mpv:
            try:
                self.mpv.ao_mute = False
                self.mpv.ao_volume = 100
            except Exception:
                pass  # saída fechada ou sem controle próprio de volume
        return False

    # Controles
    def play(self, url, start=0, user_agent=None):
        self.loaded = False
        if not self.mpv:
            self.pending = (url, start, user_agent)
            return
        self.state.pop("time-pos", None)
        self.state.pop("duration", None)
        self.mpv["user-agent"] = user_agent
        self.mpv["start"] = str(int(start)) if start else "none"
        self.mpv["pause"] = False
        self.mpv.command("loadfile", url, "replace")

    def add_subtitle(self, path):
        if self.mpv and self.loaded:
            try:
                self.mpv.command("sub-add", path, "select")
                return True
            except Exception:
                pass
        return False

    def stop(self):
        self.pending = None
        self.loaded = False
        if self.mpv:
            self.mpv.command("stop")

    def set(self, name, value):
        if self.mpv:
            try:
                self.mpv[name] = value
                return True
            except Exception:  # propriedade indisponível no momento (nada tocando, p.ex.)
                pass
        return False

    def get(self, name):
        try:
            return self.mpv[name] if self.mpv else None
        except Exception:
            return None

    def seek(self, value, mode="relative"):
        if self.mpv and self.loaded:
            try:
                self.mpv.command("seek", str(value), mode)
            except Exception:
                pass

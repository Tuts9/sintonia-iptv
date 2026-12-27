"""Tela de reprodução: vídeo, controles, lista de canais e guia."""
import re
import time
from pathlib import Path

from gi.repository import Gdk, GLib, GObject, Gtk

from . import api
from .video import Video
from .widgets import Rows, button, clock, label, run_async

RETRIES = 5
ASPECTS = [("Original", "-1"), ("16:9", "16:9"), ("4:3", "4:3"), ("21:9", "21:9")]
SLEEP = [(0, "Desligado"), (15, "15 minutos"), (30, "30 minutos"), (45, "45 minutos"), (60, "1 hora"),
         (90, "1 h 30"), (-1, "Fim deste vídeo")]
NEXT_CARD = 25  # segundos finais em que aparece o convite para o próximo episódio
UNATTENDED = 3  # episódios seguidos sem ninguém mexer antes de perguntar
INTRO_RE = re.compile(r"intro|abertura|opening|recap|resumo", re.I)
SPEEDS = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]


def recordings_folder():
    videos = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS) or str(Path.home())
    return Path(videos) / "Sintonia"


class Player(Gtk.Overlay):
    __gsignals__ = {"closed": (GObject.SignalFlags.RUN_FIRST, None, ()),
                    "mini": (GObject.SignalFlags.RUN_FIRST, None, (bool,))}

    def __init__(self, app):
        super().__init__(css_classes=["player"])
        self.app = app
        self.media, self.queue, self.index, self.guide = None, [], -1, []
        self.retries = self.retry_id = self.hide_id = self.recording = 0
        self.dragging = False
        self.last_pointer = None
        self.token = 0
        self.mini = self.next_cancelled = self.asking = False
        self.unattended = 0
        self.sleep_choice = self.sleep_at = 0

        self.video = Video()
        self.video.connect("ended", self._ended)
        self.video.connect("changed", lambda *_: self._refresh())
        self.video.connect("unavailable", lambda _v, text: self._message(text))
        self.set_child(self.video)

        self.spinner = Gtk.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                   width_request=48, height_request=48, can_target=False)
        self.message = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, visible=False, wrap=True,
                                 justify=Gtk.Justification.CENTER, selectable=True, css_classes=["message"])
        self.add_overlay(self.spinner)
        self.add_overlay(self.message)
        self._build_top()
        self._build_bottom()
        self._build_side()
        self._build_extras()

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._motion)
        self.add_controller(motion)
        click = Gtk.GestureClick()
        click.connect("pressed", self._clicked)
        self.video.add_controller(click)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", lambda _c, _x, dy: self.volume.set_value(self.volume.get_value() - dy * 5) or True)
        self.video.add_controller(scroll)
        GLib.timeout_add(500, self._tick)

    # Construção
    def _build_top(self):
        self.title = label("", "title-3")
        self.subtitle = label("", "caption")
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        text.append(self.title)
        text.append(self.subtitle)
        self.star = button("non-starred-symbolic", "Favoritar (S)", self.toggle_favorite)
        self.list_button = button("view-list-symbolic", "Canais e guia (L)", self.toggle_side)
        self.top = Gtk.Box(spacing=10, valign=Gtk.Align.START, css_classes=["osd-top"])
        for w in (button("go-previous-symbolic", "Voltar (Esc)", self.leave), text, self.star, self.list_button,
                  button("view-restore-symbolic", "Miniatura (I)", lambda: self.set_mini(True))):
            self.top.append(w)
        self.add_overlay(self.top)

    def _build_bottom(self):
        self.position = label("00:00", "numeric")
        self.duration = label("00:00", "numeric")
        self.bar = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, hexpand=True, draw_value=False)
        self.bar.set_range(0, 1)
        self.bar.connect("change-value", self._scrub)
        self.seek_row = Gtk.Box(spacing=10)
        for w in (self.position, self.bar, self.duration):
            self.seek_row.append(w)

        self.play_button = button("media-playback-pause-symbolic", "Pausar (Espaço)", self.toggle_pause)
        self.prev_button = button("media-skip-backward-symbolic", "Anterior (Page Up)", lambda: self.step(-1))
        self.next_button = button("media-skip-forward-symbolic", "Próximo (Page Down)", lambda: self.step(1))
        self.live = label("● AO VIVO", "recording", "caption-heading")
        self.record_button = button("media-record-symbolic", "Gravar (R)", self.toggle_record)
        self.volume = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, draw_value=False, width_request=110)
        self.volume.set_range(0, 100)
        self.volume.set_value(self.app.settings.get("volume", 100))
        self.volume.connect("value-changed", self._volume_changed)
        self.mute_button = button("audio-volume-high-symbolic", "Mudo (M)", self.toggle_mute)
        self.options = Gtk.MenuButton(icon_name="emblem-system-symbolic", valign=Gtk.Align.CENTER,
                                      tooltip_text="Áudio, legendas, velocidade e proporção",
                                      css_classes=["flat", "circular"], direction=Gtk.ArrowType.UP)
        self.options.set_create_popup_func(self._options_popup)
        row = Gtk.Box(spacing=6)
        for w in (self.prev_button, self.play_button, self.next_button, self.live, Gtk.Box(hexpand=True),
                  self.record_button, self.mute_button, self.volume, self.options,
                  button("view-fullscreen-symbolic", "Tela cheia (F)", self.toggle_fullscreen)):
            row.append(w)
        self.bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.END,
                              css_classes=["osd-bottom"])
        self.bottom.append(self.seek_row)
        self.bottom.append(row)
        self.add_overlay(self.bottom)

    def _build_side(self):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _f, item: item.set_child(label("", margin_top=8, margin_bottom=8,
                                                                       margin_start=12, margin_end=12)))
        factory.connect("bind", self._bind_channel)
        self.channels = Gtk.ListView(factory=factory, single_click_activate=True)
        self.channels.connect("activate", lambda _l, pos: self.jump(pos))
        self.guide_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.guide_list.connect("row-activated", self._guide_activated)
        pages = Gtk.Stack(vexpand=True)
        for name, title, child in (("list", "Lista", self.channels), ("guide", "Guia", self.guide_list)):
            pages.add_titled(Gtk.ScrolledWindow(child=child, hscrollbar_policy=Gtk.PolicyType.NEVER), name, title)
        self.side_pages = pages
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=340, css_classes=["side"])
        box.append(Gtk.StackSwitcher(stack=pages, halign=Gtk.Align.CENTER, margin_top=10))
        box.append(pages)
        self.side = Gtk.Revealer(child=box, halign=Gtk.Align.END, visible=False,
                                 transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT)
        self.side.connect("notify::child-revealed",
                          lambda *_: self.side.set_visible(self.side.get_reveal_child()))
        self.add_overlay(self.side)

    def _build_extras(self):
        self.skip = Gtk.Button(css_classes=["pill"], visible=False, halign=Gtk.Align.END, valign=Gtk.Align.END,
                               margin_end=24, margin_bottom=120)
        self.skip.connect("clicked", lambda *_: self._skip_intro())
        self.add_overlay(self.skip)

        self.next_label = label("", "heading")
        self.next_name = label("", wrap=True, max_width_chars=34)
        self.next_go = Gtk.Button(css_classes=["suggested-action", "pill"])
        self.next_go.connect("clicked", lambda *_: self._accept_next())
        self.next_no = Gtk.Button(css_classes=["pill"])
        self.next_no.connect("clicked", lambda *_: self._refuse_next())
        choices = Gtk.Box(spacing=8)
        choices.append(self.next_go)
        choices.append(self.next_no)
        self.next_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=["next-card"],
                                 visible=False, halign=Gtk.Align.END, valign=Gtk.Align.END, margin_end=24,
                                 margin_bottom=120)
        for w in (self.next_label, self.next_name, choices):
            self.next_card.append(w)
        self.add_overlay(self.next_card)

        self.mini_title = label("", "caption-heading", hexpand=True)
        self.mini_bar = Gtk.Box(spacing=4, valign=Gtk.Align.END, visible=False, css_classes=["mini-bar"])
        self.mini_play = button("media-playback-pause-symbolic", "Pausar", self.toggle_pause)
        for w in (self.mini_title, self.mini_play, button("view-fullscreen-symbolic", "Voltar ao player",
                                                          lambda: self.set_mini(False)),
                  button("window-close-symbolic", "Fechar", self.close)):
            self.mini_bar.append(w)
        self.add_overlay(self.mini_bar)

    # Miniatura
    def set_mini(self, mini):
        if mini == self.mini or (mini and not self.media):
            return
        self.mini = mini
        if mini:
            self.get_root().unfullscreen()
            self.side.set_reveal_child(False)
            self.side.set_visible(False)
            self._side_margin()
            self.video.set("sub-pos", 100)
            self.set_cursor(None)
        for w in (self.top, self.bottom):
            w.set_visible(not mini)
        self.skip.set_visible(False)
        self.next_card.set_visible(False)
        self.mini_bar.set_visible(mini)
        (self.add_css_class if mini else self.remove_css_class)("mini")
        self.set_overflow(Gtk.Overflow.HIDDEN if mini else Gtk.Overflow.VISIBLE)
        self.set_size_request(*((400, 225) if mini else (-1, -1)))
        for set_align in (self.set_halign, self.set_valign):
            set_align(Gtk.Align.END if mini else Gtk.Align.FILL)
        self.set_margin_end(20 if mini else 0)
        self.set_margin_bottom(20 if mini else 0)
        self.emit("mini", mini)
        if not mini:
            self.wake()

    def leave(self):
        if self.app.pref("mini_on_back", False) and self.video.loaded:
            self.set_mini(True)
        else:
            self.close()

    # Próximo episódio e abertura
    @property
    def has_next(self):
        return bool(self.media) and self.media["kind"] == "episode" and self.index + 1 < len(self.queue)

    def _show_next(self, title, go, no):
        following = self.queue[self.index + 1]
        self.next_label.set_label(title)
        self.next_name.set_label("  ·  ".join(x for x in (following["name"], following.get("subtitle")) if x))
        self.next_go.set_label(go)
        self.next_no.set_label(no)
        self.next_card.set_visible(True)

    def _accept_next(self):
        self.unattended = 0
        self.next_card.set_visible(False)
        if self.has_next:
            self._save_progress(finished=True)
            self.video.loaded = False  # impede que a troca regrave a posição atual por cima
            self.step(1)

    def _refuse_next(self):
        self.next_card.set_visible(False)
        self.next_cancelled = True
        if self.asking:
            self.close()

    def _update_extras(self, position, duration):
        """Convite do próximo episódio e botão de pular abertura, conforme o ponto do vídeo."""
        left = duration - position
        near_end = self.has_next and duration > 120 and 0 < left <= NEXT_CARD
        if self.asking:
            return
        if near_end and self.app.pref("autoplay", True) and not self.next_cancelled and not self.mini \
                and self.sleep_choice != -1:
            self._show_next(f"Próximo episódio em {int(left)} s", "Assistir agora", "Cancelar")
        else:
            self.next_card.set_visible(False)
        chapters, current = self.video.state.get("chapter-list") or [], self.video.state.get("chapter")
        named = isinstance(current, int) and 0 <= current < len(chapters) - 1 and \
            INTRO_RE.search(chapters[current].get("title") or "")
        if named:
            self.skip.set_label("Pular abertura")
            self.skip.target = chapters[current + 1]["time"]
        else:
            # Sem marcação no arquivo não dá para saber onde a abertura acaba; 1:25 é a duração típica.
            self.skip.set_label("Avançar 1:25")
            self.skip.target = None
        early = self.media["kind"] == "episode" and duration > 600 and 3 < position < 300 and self.bottom.get_visible()
        self.skip.set_visible(bool(named or early) and not self.mini)

    def _skip_intro(self):
        if self.skip.target is None:
            self.video.seek(85)
        else:
            self.video.seek(self.skip.target, "absolute")
        self.skip.set_visible(False)

    # Reprodução
    def open(self, queue, index):
        self.queue = queue
        self.channels.set_model(Gtk.NoSelection(model=Rows(queue)))
        self._start(index)

    def _start(self, index):
        self._finish_current()
        self.index, self.media = index, self.queue[index]
        self.retries = 0
        self.next_cancelled = self.asking = False
        self.next_card.set_visible(False)
        self.skip.set_visible(False)
        self._load_guide()
        self._load()

    def jump(self, index):
        self._start(index)

    def step(self, delta):
        if len(self.queue) > 1:
            target = self.index + delta
            if self.media["kind"] == "live":
                target %= len(self.queue)
            if 0 <= target < len(self.queue):
                self._start(target)

    @property
    def is_live(self):
        return bool(self.media) and self.media["kind"] == "live"

    def _load(self):
        media, app = self.media, self.app
        start = 0
        if media["kind"] in ("movie", "episode"):
            position, duration = app.store.progress(app.owner, media["kind"], media["id"])
            if media.get("restart"):
                media.pop("restart")
            elif 30 < position < (duration or position + 1) * 0.95:
                start = position - 5
        elif self.is_live:
            app.store.save_progress(app.owner, media)
        self.title.set_label(media["name"])
        self.subtitle.set_label(media.get("subtitle", ""))
        self.mini_title.set_label(media["name"])
        self.message.set_visible(False)
        self._set_star()
        self.seek_row.set_visible(not self.is_live)
        self.live.set_visible(self.is_live)
        self.star.set_visible(media["kind"] in ("live", "movie"))
        self.record_button.set_visible(self.is_live)
        self.prev_button.set_visible(len(self.queue) > 1)
        self.next_button.set_visible(len(self.queue) > 1)
        self.wake()
        if self.video.problem:
            self._message(self.video.problem)
            return
        try:
            url = app.stream_url(media)
        except api.ProviderError as e:
            self._message(str(e))
            return
        self.video.set("volume", self.volume.get_value())
        self.video.set("speed", 1.0 if self.is_live else getattr(self, "speed", 1.0))
        # O mpv mantém faixa e atraso escolhidos no vídeo anterior; cada vídeo começa pelas preferências.
        subs = app.pref("sub_lang", "auto")
        for name, value in (("aid", "auto"), ("sid", "no" if subs == "no" else "auto"), ("sub-delay", 0),
                            ("audio-delay", 0), ("alang", app.pref("audio_lang", "")),
                            ("slang", "" if subs in ("no", "auto") else subs),
                            ("sub-scale", app.pref("sub_scale", 1.0))):
            self.video.set(name, value)
        self.video.play(url, start, app.account.get("user_agent") or api.DEFAULT_UA)
        self._refresh()

    def _ended(self, _video, error):
        self._stop_record()
        if not self.media:
            return
        if self.is_live or error:
            # Canais ao vivo não têm fim: qualquer parada é queda de conexão.
            if self.retries < RETRIES:
                self.retries += 1
                self._save_progress()
                self._message(f"Sinal caiu. Reconectando ({self.retries}/{RETRIES})…")
                self.retry_id = GLib.timeout_add(min(8000, 1000 * 2 ** (self.retries - 1)), self._retry)
            else:
                self._message("Não consegui reproduzir. O sinal pode estar fora do ar ou sua conta "
                              "pode estar em uso em outro aparelho.")
            return
        self._save_progress(finished=True)
        if self.sleep_choice == -1:
            self._sleep_now()
        elif self.has_next and self.app.pref("autoplay", True) and not self.next_cancelled:
            self.unattended += 1
            if self.unattended >= UNATTENDED and self.app.pref("still_there", True):
                self.asking = True
                self.set_mini(False)
                self._show_next("Ainda está assistindo?", "Continuar", "Sair")
            else:
                self.step(1)
        else:
            self.close()

    def _retry(self):
        self.retry_id = 0
        if self.media:
            self._load()
        return False

    def _save_progress(self, finished=False):
        m, s = self.media, self.video.state
        position, duration = s.get("time-pos") or 0, s.get("duration") or 0
        if m and m["kind"] in ("movie", "episode") and duration and (finished or position > 5):
            saved = {k: v for k, v in m.items() if k not in ("fraction", "resume", "restart")}
            self.app.store.save_progress(self.app.owner, saved, duration if finished else position, duration)

    def _finish_current(self):
        if self.retry_id:
            GLib.source_remove(self.retry_id)
            self.retry_id = 0
        self._stop_record()
        if self.video.loaded:
            self._save_progress()

    def close(self):
        if not self.media:
            return
        self._finish_current()
        self.media = None
        self.asking = False
        self.next_card.set_visible(False)
        self.skip.set_visible(False)
        self.video.stop()
        self.spinner.stop()
        self.side.set_reveal_child(False)
        self._side_margin()
        self.get_root().unfullscreen()
        self.set_mini(False)
        self._set_sleep(0)
        self.unattended = 0
        self.emit("closed")

    # Estado na tela
    def _message(self, text):
        self.message.set_label(text)
        self.message.set_visible(True)
        self.spinner.stop()

    def _refresh(self):
        s = self.video.state
        paused = bool(s.get("pause"))
        self.play_button.set_icon_name(f"media-playback-{'start' if paused else 'pause'}-symbolic")
        self.mini_play.set_icon_name(self.play_button.get_icon_name())
        waiting = bool(self.media) and not self.asking and not self.message.get_visible() and (
            not self.video.loaded or bool(s.get("paused-for-cache")))
        self.spinner.set_spinning(waiting)
        self.app.keep_awake(bool(self.media) and not paused)

    def _tick(self):
        if not self.media:
            return True
        s = self.video.state
        position, duration = s.get("time-pos") or 0, s.get("duration") or 0
        if self.video.loaded:
            if self.message.get_visible():
                self.message.set_visible(False)
            if position > 20:
                self.retries = 0
        if not self.is_live and not self.dragging and duration:
            self.bar.set_range(0, duration)
            self.bar.set_value(position)
            self._update_extras(position, duration)
            self.position.set_label(clock(position))
            self.duration.set_label(clock(duration))
        if self.sleep_at and time.time() >= self.sleep_at:
            self._sleep_now()
            return True
        if self.recording:
            self.record_button.set_tooltip_text(f"Gravando {clock(time.time() - self.recording)} (R)")
        if self.video.loaded and time.time() - getattr(self, "saved_at", 0) > 15:
            self.saved_at = time.time()
            self._save_progress()
        return True

    def _set_sleep(self, minutes):
        self.sleep_choice = minutes
        self.sleep_at = time.time() + minutes * 60 if minutes > 0 else 0

    def _sleep_now(self):
        self.close()
        self.app.toast("Timer encerrado. Boa noite!")

    def wake(self):
        if self.mini:
            return
        for w in (self.top, self.bottom):
            w.set_visible(True)
        self.video.set("sub-pos", 86)  # tira a legenda de trás dos controles
        self.set_cursor(None)
        if self.hide_id:
            GLib.source_remove(self.hide_id)
        self.hide_id = GLib.timeout_add(3000, self._hide)

    def _hide(self):
        self.hide_id = 0
        busy = self.options.get_active() or self.side.get_reveal_child() or self.video.state.get("pause")
        if self.media and not self.mini and not busy and not self.message.get_visible():
            self.top.set_visible(False)
            self.bottom.set_visible(False)
            self.video.set("sub-pos", 100)
            self.set_cursor(Gdk.Cursor.new_from_name("none"))
        return False

    def _motion(self, _c, x, y):
        # O GTK repete "motion" quando o layout muda, mesmo com o mouse parado.
        if (x, y) != self.last_pointer:
            self.last_pointer = (x, y)
            self.unattended = 0
            self.wake()

    def _clicked(self, _g, count, _x, _y):
        if self.mini:
            self.set_mini(False)
        elif self.side.get_reveal_child():
            self.toggle_side()
        elif count == 2:
            self.toggle_fullscreen()

    # Comandos
    def toggle_pause(self):
        self.video.set("pause", not self.video.state.get("pause"))
        self.wake()

    def toggle_fullscreen(self):
        root = self.get_root()
        root.unfullscreen() if root.is_fullscreen() else root.fullscreen()

    def toggle_mute(self):
        self.muted = not getattr(self, "muted", False)
        self.video.set("mute", self.muted)
        self.mute_button.set_icon_name(f"audio-volume-{'muted' if self.muted else 'high'}-symbolic")

    def _volume_changed(self, scale):
        self.video.set("volume", scale.get_value())
        self.app.settings["volume"] = scale.get_value()
        self.wake()

    def _scrub(self, _scale, _kind, value):
        self.dragging = True
        self.position.set_label(clock(value))
        if getattr(self, "scrub_id", 0):
            GLib.source_remove(self.scrub_id)
        self.scrub_id = GLib.timeout_add(200, self._scrub_done, value)
        self.wake()
        return False

    def _scrub_done(self, value):
        self.scrub_id = 0
        self.video.seek(value, "absolute")
        self.video.state["time-pos"] = value
        self.dragging = False
        return False

    def toggle_favorite(self):
        if self.media and self.media["kind"] in ("live", "movie"):
            self.app.toggle_favorite(self.media["kind"], self.media["id"])
            self._set_star()

    def _set_star(self):
        on = (self.media["kind"], self.media["id"]) in self.app.favorites
        self.star.set_icon_name("starred-symbolic" if on else "non-starred-symbolic")

    def toggle_record(self):
        if self.recording:
            self._stop_record()
            return
        if not (self.is_live and self.video.loaded):
            return
        folder = recordings_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.app.toast("Não consegui criar a pasta de gravações.")
            return
        safe = re.sub(r"[^\w .-]", "_", self.media["name"]).strip(". ")[:80] or "Canal"
        path = folder / f"{safe} {time.strftime('%Y-%m-%d %H-%M-%S')}.mkv"
        if self.video.set("stream-record", str(path)):
            self.recording, self.record_path = time.time(), path
            self.record_button.add_css_class("recording")
            self.app.toast(f"Gravando em {folder}")
        else:
            self.app.toast("Não consegui iniciar a gravação.")

    def _stop_record(self):
        if self.recording:
            self.video.set("stream-record", "")
            self.recording = 0
            self.record_button.remove_css_class("recording")
            self.record_button.set_tooltip_text("Gravar (R)")
            GLib.timeout_add(500, self._check_record, self.record_path)

    def _check_record(self, path):
        saved = path.exists() and path.stat().st_size > 0
        self.app.toast(f"Gravação salva: {path.name}" if saved else "A gravação falhou: nada foi salvo.")
        return False

    def key(self, keyval):
        name = Gdk.keyval_name(keyval) or ""
        self.unattended = 0
        relative = {"Left": -10, "Right": 10}
        if name == "Escape":
            if self.side.get_reveal_child():
                self.toggle_side()
            elif self.get_root().is_fullscreen():
                self.get_root().unfullscreen()
            else:
                self.leave()
        elif name in relative and not self.is_live:
            self.video.seek(relative[name])
            self.wake()
        elif name in ("Up", "Down") and not self.side.get_reveal_child():
            self.volume.set_value(self.volume.get_value() + (5 if name == "Up" else -5))
        else:
            action = {"space": self.toggle_pause, "f": self.toggle_fullscreen, "F11": self.toggle_fullscreen,
                      "m": self.toggle_mute, "l": self.toggle_side, "r": self.toggle_record,
                      "s": self.toggle_favorite, "i": lambda: self.set_mini(True),
                      "n": self._accept_next, "AudioPlay": self.toggle_pause, "Page_Up": lambda: self.step(-1),
                      "Page_Down": lambda: self.step(1)}.get(name if len(name) > 1 else name.lower())
            if not action:
                return False
            action()
        return True

    # Opções
    def _options_popup(self, menu):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=10, margin_bottom=10,
                      margin_start=10, margin_end=10)
        tracks = self.video.state.get("track-list") or []
        for kind, title, prop in (("audio", "Áudio", "aid"), ("sub", "Legendas", "sid")):
            found = [t for t in tracks if t.get("type") == kind]
            if not found:
                continue
            names = [" · ".join(str(x) for x in (t.get("lang"), t.get("title")) if x) or f"Faixa {t['id']}"
                     for t in found]
            values = [t["id"] for t in found]
            selected = next((i for i, t in enumerate(found) if t.get("selected")), None)
            if kind == "sub":
                names, values = ["Desligadas", *names], ["no", *values]
                selected = 0 if selected is None else selected + 1
            box.append(self._choice(title, names, selected or 0, lambda i, p=prop, v=values: self.video.set(p, v[i])))
            if kind == "audio" or selected:
                box.append(self._delay(f"Atraso: {title.lower()}", f"{kind}-delay"))
        if not self.is_live:
            speed = getattr(self, "speed", 1.0)
            box.append(self._choice("Velocidade", [f"{s:g}×" for s in SPEEDS], SPEEDS.index(speed), self._set_speed))
        if not self.is_live:
            load = Gtk.Button(label="Abrir legenda do computador…")
            load.connect("clicked", lambda *_: (menu.popdown(), self._pick_subtitle()))
            box.append(load)
        box.append(self._choice("Timer para dormir", [s[1] for s in SLEEP],
                                [s[0] for s in SLEEP].index(self.sleep_choice), lambda i: self._set_sleep(SLEEP[i][0])))
        box.append(self._choice("Proporção", [a[0] for a in ASPECTS], getattr(self, "aspect", 0), self._set_aspect))
        menu.set_popover(Gtk.Popover(child=box))

    def _delay(self, title, prop):
        row = Gtk.Box(spacing=16)
        row.append(label(title, hexpand=True))
        spin = Gtk.SpinButton.new_with_range(-10, 10, 0.1)
        spin.set_digits(1)
        spin.set_value(self.video.get(prop) or 0)
        spin.connect("value-changed", lambda s: self.video.set(prop, s.get_value()))
        row.append(spin)
        return row

    def _pick_subtitle(self):
        def done(dialog, result):
            try:
                path = dialog.open_finish(result).get_path()
            except GLib.Error:
                return  # cancelado
            self.app.toast("Legenda carregada." if path and self.video.add_subtitle(path)
                           else "Não consegui abrir essa legenda.")
        kinds = Gtk.FileFilter(name="Legendas")
        for ext in ("srt", "ass", "ssa", "vtt", "sub"):
            kinds.add_suffix(ext)
        Gtk.FileDialog(title="Escolha a legenda", default_filter=kinds).open(self.get_root(), None, done)

    def _choice(self, title, names, selected, changed):
        row = Gtk.Box(spacing=16)
        row.append(label(title, hexpand=True))
        drop = Gtk.DropDown.new_from_strings(names)
        drop.set_selected(selected)
        drop.connect("notify::selected", lambda d, _p: changed(d.get_selected()))
        row.append(drop)
        return row

    def _set_speed(self, i):
        self.speed = SPEEDS[i]
        self.video.set("speed", self.speed)

    def _set_aspect(self, i):
        self.aspect = i
        self.video.set("video-aspect-override", ASPECTS[i][1])

    # Lista lateral e guia
    def toggle_side(self):
        show = not self.side.get_reveal_child()
        if show:
            self.side.set_visible(True)
        self.side.set_reveal_child(show)
        self._side_margin()
        self.wake()

    def _side_margin(self):
        for w in (self.top, self.bottom):
            w.set_margin_end(340 if self.side.get_reveal_child() else 0)

    def _bind_channel(self, _f, item):
        w, data = item.get_child(), item.get_item().data
        w.set_label(data["name"])
        (w.add_css_class if item.get_position() == self.index else w.remove_css_class)("now")

    def _load_guide(self):
        self.token += 1
        token, media, app = self.token, self.media, self.app
        # Rebind para destacar o item atual na lista.
        self.channels.set_model(Gtk.NoSelection(model=Rows(self.queue)))
        self.guide = []
        self._show_guide("Carregando guia…" if self.is_live else "Sem guia para este conteúdo.")
        if self.is_live:
            run_async(app.pool, lambda: app.load_epg(media), lambda g: token == self.token and self._set_guide(g),
                      lambda _e: token == self.token and self._show_guide("Guia indisponível."))

    def _set_guide(self, guide):
        self.guide = guide
        now = time.time()
        current = next((p for p in guide if p["start"] <= now < p["stop"]), None)
        if current and self.is_live:
            self.subtitle.set_label(f"Agora: {current['title']} (até {time.strftime('%H:%M', time.localtime(current['stop']))})")
        self._show_guide("" if guide else "Este canal não tem guia.")

    def _show_guide(self, empty):
        while row := self.guide_list.get_row_at_index(0):
            self.guide_list.remove(row)
        if empty:
            self.guide_list.append(Gtk.ListBoxRow(activatable=False, selectable=False, child=label(
                empty, "dim-label", margin_top=16, margin_start=12)))
            return
        now, days = time.time(), self.media.get("archive") or 0
        for p in self.guide:
            replay = p["stop"] <= now and days and p["stop"] > now - days * 86400 and p["local"]
            if p["stop"] <= now and not replay:
                continue
            box = Gtk.Box(spacing=10, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
            box.append(label(time.strftime("%d/%m %H:%M", time.localtime(p["start"])), "numeric", "dim-label"))
            box.append(label(p["title"], *(["now"] if p["start"] <= now < p["stop"] else []), hexpand=True))
            if replay:
                box.append(Gtk.Image(icon_name="media-playback-start-symbolic", tooltip_text="Assistir do início"))
            future = p["start"] > now + 60
            if future:
                mark = Gtk.Image(icon_name="alarm-symbolic", tooltip_text="Lembrar quando começar",
                                 opacity=1 if self.app.reminder(self.media, p) else 0.25)
                box.append(mark)
            row = Gtk.ListBoxRow(child=box, activatable=bool(replay or future), tooltip_text=p["desc"][:400] or None)
            row.programme, row.mark = p, mark if future else None
            self.guide_list.append(row)

    def _guide_activated(self, _l, row):
        p, channel = row.programme, self.media
        if row.mark:
            on = self.app.toggle_reminder(channel, p)
            row.mark.set_opacity(1 if on else 0.25)
            self.app.toast("Aviso você quando começar, se o Sintonia estiver aberto." if on else "Lembrete removido.")
            return
        self.toggle_side()
        self.open([{"kind": "catchup", "id": channel["id"], "name": p["title"], "programme": p,
                    "subtitle": f"{channel['name']} · replay"}], 0)

"""Capas e logos: baixa em segundo plano, guarda em disco e reduz para o tamanho do cartão."""
import hashlib
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from gi.repository import Gdk, GdkPixbuf, GLib

from . import api

MAX_BYTES = 8 * 1024 * 1024
MEMORY = 400


class Images:
    def __init__(self, folder):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.pool = ThreadPoolExecutor(6, thread_name_prefix="capas")
        self.memory = OrderedDict()
        self.failed = set()

    def load(self, url, width, height, still_wanted, done):
        """Chama done(textura) na thread da interface, se ainda interessar."""
        key = (url, width, height)
        if key in self.memory:
            self.memory.move_to_end(key)
            done(self.memory[key])
        elif url.startswith(("http://", "https://")) and url not in self.failed:
            self.pool.submit(self._work, key, still_wanted, done)

    def _work(self, key, still_wanted, done):
        url, width, height = key
        if not still_wanted():  # o cartão já rolou para fora da tela
            return
        path = self.folder / hashlib.sha256(url.encode()).hexdigest()
        try:
            if not path.exists():
                with api._open(url, None, 15) as r:
                    data = r.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError
                tmp = path.with_suffix(f".{os.getpid()}.{id(key)}")
                tmp.write_bytes(data)
                os.replace(tmp, path)
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, height, True)
        except (api.ProviderError, GLib.Error, OSError, ValueError):
            self.failed.add(url)
            return
        GLib.idle_add(self._deliver, key, pixbuf, still_wanted, done, priority=GLib.PRIORITY_HIGH_IDLE + 10)

    def _deliver(self, key, pixbuf, still_wanted, done):
        texture = self.memory[key] = Gdk.Texture.new_for_pixbuf(pixbuf)
        while len(self.memory) > MEMORY:
            self.memory.popitem(last=False)
        if still_wanted():
            done(texture)
        return False

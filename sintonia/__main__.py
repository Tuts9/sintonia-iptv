import os
import sys

import gi

for name, version in (("Gtk", "4.0"), ("Adw", "1"), ("Gdk", "4.0"), ("GdkPixbuf", "2.0")):
    gi.require_version(name, version)

if getattr(sys, "frozen", False):
    # O python-mpv procura a libmpv pelo PATH.
    os.environ["PATH"] = sys._MEIPASS + os.pathsep + os.environ.get("PATH", "")

if len(sys.argv) == 3 and sys.argv[1] == "--verificar":
    from sintonia import selfcheck
    sys.exit(selfcheck.run(sys.argv[2]))

from sintonia.app import App  # noqa: E402  (as versões precisam ser fixadas antes)

sys.exit(App().run(sys.argv))

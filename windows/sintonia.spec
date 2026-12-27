# PyInstaller, executado dentro do MSYS2 (UCRT64). Uso: pyinstaller windows/sintonia.spec
import os
import sys

root = os.path.dirname(SPECPATH)
mingw = os.path.dirname(sys.executable)
a = Analysis(
    [os.path.join(root, "windows", "iniciar.py")],
    pathex=[root],
    binaries=[(os.path.join(mingw, "libmpv-2.dll"), ".")],
    datas=[(os.path.join(root, "sintonia", f), "sintonia") for f in ("style.css", "sintonia.svg")],
    hiddenimports=["mpv", "sintonia.dpapi", "sintonia.selfcheck"],
    hooksconfig={"gi": {"module-versions": {"Gtk": "4.0", "Gdk": "4.0", "Adw": "1"},
                        "icons": ["Adwaita"], "themes": [], "languages": ["pt_BR"]}},
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="Sintonia", console=False,
          icon=os.path.join(root, "windows", "sintonia.ico"))
COLLECT(exe, a.binaries, a.datas, name="Sintonia")

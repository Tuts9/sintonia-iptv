#!/bin/sh
# Cria o atalho no menu de aplicativos, só para o seu usuário. Não precisa de sudo.
set -e
here="$(dirname "$(readlink -f "$0")")"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
mkdir -p "$data/applications" "$data/icons/hicolor/scalable/apps"
cp "$here/sintonia/sintonia.svg" "$data/icons/hicolor/scalable/apps/br.sintonia.Player.svg"
cat > "$data/applications/br.sintonia.Player.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Sintonia
Comment=Player de IPTV
Exec="$here/sintonia.sh"
Icon=br.sintonia.Player
Categories=AudioVideo;Video;Player;TV;
StartupNotify=true
StartupWMClass=br.sintonia.Player
EOF
touch "$data/icons/hicolor"  # avisa o sistema que o ícone mudou
python3 -c 'import mpv' 2>/dev/null || echo "Falta o motor de vídeo. Rode: sudo apt install python3-mpv"
echo "Pronto: procure por Sintonia no menu de aplicativos."

# Sintonia

Player de IPTV para Linux e Windows (GTK4 + mpv). Funciona com contas Xtream Codes e listas M3U.
Não traz nenhum conteúdo: use os dados do seu provedor.

## Instalar no Windows

Windows 10 ou 11, 64 bits.

1. Abra a página de [versões](https://github.com/Tuts9/sintonia-iptv/releases/latest).
2. Baixe o arquivo que termina em `Windows-Instalador.exe` e execute.
3. O instalador não é assinado, então o Windows pode mostrar "O Windows protegeu o computador".
   Se você baixou desta página, clique em **Mais informações** e depois em **Executar assim mesmo**.
4. Abra o Sintonia pelo menu Iniciar.

O motor de vídeo já vem junto e não é preciso ser administrador. Se preferir não instalar, baixe o arquivo
`Windows-Portatil.zip`, extraia a pasta inteira e abra `Sintonia.exe`.

Para atualizar, execute o instalador da versão nova por cima. Para remover, use Configurações → Aplicativos.

## Instalar no Linux

Precisa de GTK 4 e libadwaita 1.5 ou mais novos: Ubuntu 24.04, Zorin OS 18, Linux Mint 22, Debian 13 ou posteriores.
Testado no Zorin OS 18.

```bash
sudo apt install git python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-secret-1 python3-mpv
```

```bash
git clone https://github.com/Tuts9/sintonia-iptv.git ~/sintonia
```

```bash
~/sintonia/instalar.sh
```

O último comando cria o atalho no menu de aplicativos. Mantenha a pasta `~/sintonia`: o programa roda a partir dela.

Para atualizar:

```bash
git -C ~/sintonia pull
```

Para remover:

```bash
rm -r ~/sintonia ~/.local/share/applications/br.sintonia.Player.desktop ~/.local/share/icons/hicolor/scalable/apps/br.sintonia.Player.svg
```

## Primeiro acesso

Digite servidor, usuário e senha do seu provedor. Para lista M3U, cole o link (ou abra o arquivo) e deixe usuário
e senha em branco.

## Atalhos

| Tecla | Ação |
|---|---|
| Espaço | pausar |
| F / duplo clique | tela cheia |
| ← → | voltar / avançar 10 s |
| ↑ ↓ / roda do mouse | volume |
| Page Up / Page Down | canal ou episódio anterior / próximo |
| L | lista de canais e guia |
| S / R / M | minha lista / gravar / mudo |
| I / N | miniatura / próximo episódio |
| Ctrl+F | buscar |

Clique com o botão direito num cartão para abrir as opções dele.

## Recursos

- Tela "Para você": destaques, continuar assistindo, sugestões pelo que você viu ou curtiu, novidades das suas séries.
- Perfis com lista e histórico separados, perfil infantil, PIN e bloqueio de conteúdo adulto.
- Próximo episódio com contagem, "ainda está assistindo?", timer para dormir e miniatura.
- Idioma preferido, tamanho e atraso de legenda, legenda externa.
- Guia, replay, lembretes (com o app aberto) e gravação.

O perfil infantil e o bloqueio adulto se baseiam no nome das categorias do provedor. O PIN é uma barreira
para crianças; quem tem acesso aos arquivos do seu usuário consegue contorná-lo.

## Onde ficam os dados

| | Linux | Windows |
|---|---|---|
| Usuário e senha | chaveiro do sistema (sem ele, `contas.json` legível só por você) | `contas.json`, cifrado com a sua conta do Windows |
| Catálogo, perfis e progresso | `~/.local/share/sintonia` | `%LOCALAPPDATA%\sintonia` |
| Gravações | pasta `Sintonia` dentro de Vídeos | pasta `Sintonia` dentro de Vídeos |

Em listas M3U, os links salvos no catálogo contêm a sua senha. Não compartilhe essa pasta.

## Testes

```bash
python3 -m unittest tests.test_core
```

`tests/ui_smoke.py PASTA [VIDEO]` e `tests/ui_playback.py PASTA VIDEO [recursos]` abrem o app contra um provedor de mentira e salvam capturas. O vídeo precisa ter mais de 60 s.

## Gerar o instalador do Windows

O GitHub Actions gera e testa o instalador a cada envio para `main`. Para publicar uma versão, atualize `VERSION`
em `sintonia/__init__.py` e envie uma tag:

```bash
git tag v0.2.0 && git push origin v0.2.0
```

O pacote do Windows inclui componentes livres de terceiros, como GTK, libadwaita, mpv e FFmpeg (GPL/LGPL),
obtidos do projeto [MSYS2](https://www.msys2.org), onde também está o código-fonte deles.

## Licença

O Sintonia é software livre, sob a [GNU GPL, versão 3](LICENSE). Você pode usar, modificar e redistribuir; quem
distribuir uma versão modificada precisa oferecer o código dela sob a mesma licença. O programa vem sem garantia.

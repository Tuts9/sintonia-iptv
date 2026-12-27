; Inno Setup. Instala só para o usuário atual, sem pedir administrador.
#ifndef Versao
  #define Versao "0.0.0"
#endif
[Setup]
AppId={{7D1B7E4C-6B0E-4E0B-9C55-51A70A1A5E01}
AppName=Sintonia
AppVersion={#Versao}
DefaultDirName={autopf}\Sintonia
DefaultGroupName=Sintonia
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Sintonia-{#Versao}-Windows-Instalador
SetupIconFile=sintonia.ico
UninstallDisplayIcon={app}\Sintonia.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na área de trabalho"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Sintonia\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Sintonia"; Filename: "{app}\Sintonia.exe"
Name: "{autodesktop}\Sintonia"; Filename: "{app}\Sintonia.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Sintonia.exe"; Description: "Abrir o Sintonia"; Flags: nowait postinstall skipifsilent

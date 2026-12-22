; Inno Setup 6 script for Fotothiki on Windows. Built by packaging/windows/build.ps1, which passes
;   /DAppVersion=<version> /DSourceDir=<dist\fotothiki> /DOutputDir=<dist>
; Per-user install: no administrator rights, nothing outside the user's own folders.
; The Visual C++ runtime is not installed here: the PyInstaller folder already holds vcruntime140.dll,
; msvcp140.dll and the other DLLs Python and PySide6 need, next to fotothiki.exe (build.ps1 checks this).
#ifndef AppVersion
  #error Pass the version: ISCC /DAppVersion=2.4.0 ...
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\fotothiki"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{0CDCFC7E-C4BA-4948-B047-293AF72575FB}
AppName=Fotothiki
AppVersion={#AppVersion}
AppVerName=Fotothiki {#AppVersion}
AppPublisher=Fotothiki
DefaultDirName={localappdata}\Programs\Fotothiki
DefaultGroupName=Fotothiki
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\fotothiki.exe
SetupIconFile=fotothiki.ico
OutputDir={#OutputDir}
OutputBaseFilename=Fotothiki-{#AppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
; AppUserModelID is the one set in src/fotothiki/__main__.py (APP_USER_MODEL_ID)
Name: "{autoprograms}\Fotothiki"; Filename: "{app}\fotothiki.exe"; AppUserModelID: "org.fotothiki.Fotothiki"
Name: "{autodesktop}\Fotothiki"; Filename: "{app}\fotothiki.exe"; AppUserModelID: "org.fotothiki.Fotothiki"; Tasks: desktopicon

[Run]
Filename: "{app}\fotothiki.exe"; Description: "Start Fotothiki"; Flags: nowait postinstall skipifsilent

; No [UninstallDelete] entries beyond the installed files: the settings in %APPDATA%\Fotothiki, the cache in
; %LOCALAPPDATA%\Fotothiki and every photo library stay where they are.

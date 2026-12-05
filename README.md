# MCBinder

Atari-1050-Disketten direkt unter Linux im **Midnight Commander** verwenden:

**Notebook → USB → Lotharek 10502PC/SIO2PC-USB → Atari 1050**

Ein Atari-Computer, Joystick-Kabel und ein Atari-XEX sind fuer diesen Anschlussweg
nicht erforderlich. MCBinder bietet FUSE-Dateizugriff, ATR-Sicherung und Vergleich,
Rueckschreiben sowie Quick-/Vollformatierung. Der Standard ist **nur lesen**.

Unterstuetzt: normale 1050 mit 720 × 128 Byte (SD) oder 1040 × 128 Byte (ED),
DOS-2-kompatible und ausgewaehlte MyDOS-Dateisysteme. Unbekannte oder nicht
schreibbar unterstuetzte Dateisysteme werden abgewiesen bzw. lesend behandelt.
DD, kopiergeschuetzte Originale und Flux-/Timingabbilder sind nicht enthalten.

**Geprueft:** automatische Tests, echte FUSE-/MC-Tests und Altirra-Tests
fuer SD/ED bestanden. An einer echten 1050 mit Lotharek wurden SD-Status,
DOS-Initialisierung ohne Vollformatierung, kleine Dateioperationen mit Ruecklesen
und ein lesender FUSE-Mount erfolgreich geprueft. Physische ED und mechanische
Vollformatierung bleiben gesonderte Hardwaretests. Siehe
[Bauen und Tests](docs/TESTING.md) und [Hardwaretest](docs/HARDWARETEST.md).

## Installation

```sh
git clone https://github.com/fmschleif/MCBinder.git
cd MCBinder
```


```sh
sudo apt install build-essential pkg-config libusb-1.0-0-dev libftdi1-2 \
  python3-serial libfuse2t64 fuse3 mc whiptail
make
./mcbinder --help
```

Optional: `python3 tools/install.py --install` legt nur einen Benutzer-Launcher
unter `~/.local/bin/mcbinder` an. Der Projektordner muss danach erhalten bleiben.
Keine Dienste oder MC-Einstellungen werden automatisch geaendert.
Die Paketnamen oben gelten fuer Ubuntu 24.04; auf aelteren Systemen heisst
`libfuse2t64` gegebenenfalls `libfuse2`. Fuer Entwicklertests wird zusaetzlich
py65 aus `requirements-dev.txt` benoetigt.

FUSE benoetigt hier `libfuse.so.2` und einen funktionierenden `fusermount`-
Helfer; FUSE 3 allein reicht fuer die mitgelieferte fusepy-Bindung nicht aus.

## F2-Menue in Midnight Commander

```sh
python3 tools/install_mc_menu.py --install --mountpoint /tmp/mcbinder-mnt --drive 1
```

Ergaenzt Laufwerk mounten/aushaengen, ATR-Sicherung, Vergleich,
Rueckschreiben und Quick-/Vollformatierung. Bestehende Menueeintraege bleiben
erhalten. MC danach einmal neu starten: Mounten oeffnet das aktive Panel
(Bash-Untershell erforderlich). [Bedienung und Entfernen](docs/MC_F2.md).

## Ohne Hardware ausprobieren

```sh
python3 tools/create_demo.py /tmp/mcbinder-demo.atr
./mcbinder ls --image /tmp/mcbinder-demo.atr
mkdir -p /tmp/mcbinder-mnt
./mcbinder mc /tmp/mcbinder-mnt --image /tmp/mcbinder-demo.atr
```

`mc` startet einen eigenen Mount, oeffnet MC und haengt den Mount nach dem
Beenden von MC wieder aus. Mit `--write` sind Dateioperationen erlaubt; sie
veraendern im Abbildmodus ausschliesslich die angegebene ATR-Datei.
Alternativ `mount` statt `mc` verwenden und den MC in einem zweiten Terminal
oeffnen. Aushaengen: `fusermount -u /tmp/mcbinder-mnt`.

## Echte 1050

Zuerst den [Hardwaretest](docs/HARDWARETEST.md) durchfuehren. Nur Laufwerk und
Lotharek verbinden; Atari/FujiNet und weitere SIO-Hosts bleiben abgetrennt.
Den Drucker-IPP-Dienst vorher stoppen, falls er denselben Adapter verwendet.

```sh
./mcbinder devices
./mcbinder status --drive 1 --execute
./mcbinder ls --drive 1 --execute
mkdir -p /tmp/mcbinder-mnt
./mcbinder mc /tmp/mcbinder-mnt --drive 1 --execute
```

Nach erfolgreichem Lesetest erlaubt `--write` das Kopieren **auf** die Diskette.
Vor einem Diskettenwechsel aushaengen und Kopien/Editoren schliessen. Nach
einem SIO-Fehler muss die Sitzung neu geoeffnet werden; nach Schreibfehlern
zusaetzlich Journal und Diskette pruefen. Keine automatische Wiederholung.

## Ganze Disketten

Den Dateimount vorher aushaengen. Ausgabedateien werden nicht ueberschrieben.

```sh
./mcbinder backup backup.atr --density sd --drive 1 --execute
./mcbinder verify backup.atr --drive 1 --execute
# Veraendert die eingelegte Diskette; nur mit entbehrlicher Testdiskette:
./mcbinder restore backup.atr --drive 1 --erase D1 --execute
./mcbinder format --density ed --drive 1 --erase D1 --execute
```

`restore --format` formatiert vor dem Rueckschreiben.
`format --quick` initialisiert nur die DOS-Metadaten einer bereits passend
formatierten Diskette. Vollformatierung initialisiert und prueft das ganze Abbild.
Es entsteht eine leere Datendiskette ohne bootfaehiges DOS.
Alle Befehle funktionieren mit `--image DATEI.atr` auch ohne USB.
Ohne `--execute` und ohne `--image` wird nur der Plan angezeigt.

**Quick-Format fuer eine bereits passende SD-Diskette:**

```sh
./mcbinder format --density sd --quick --drive 1 --erase D1 --execute
```

ATR-Abbilder werden sektorweise zurueckgeschrieben. Ein normales Kopieren
einer ATR-Datei im MC-Panel legt dagegen nur eine Datei im DOS-Dateisystem an.
Restore beschreibt das gesamte Medium. Standardmaessig erfolgt **kein
zusaetzliches Ruecklesen durch den PC**, um die Laufzeit und Belastung des alten
Laufwerks zu reduzieren. Die 1050-Schreibpruefung (SIO `$57`, Write with Verify),
SIO-Pruefsummen und Fehlerabbruch bleiben aktiv. Fuer zusaetzliches sektorweises
Ruecklesen plus abschliessenden Gesamtvergleich `--readback` angeben:

```sh
./mcbinder restore backup.atr --drive 1 --erase D1 --execute --readback
```

Im F2-Dialog heisst die Auswahl **Zusaetzlicher Ruecklesetest**, Standard **Nein**.
Ein spaeterer Vergleich ist separat mit `verify` bzw. F2 → ATR vergleichen moeglich.
Diese Option betrifft ATR-Restore; FUSE-Dateioperationen und Formatierung behalten
ihre bisherigen Pruefungen.

Weitere Optionen: `--serial`, `--device`, `--early-inverted-rts`, `--log`.
Laufwerksnummern D1 bis D8 werden unterstuetzt. SD/ED muss beim Backup explizit
angegeben werden; eine abweichende Laufwerksdichte wird abgewiesen.

## Entwicklung

```sh
make test PYTHON=/usr/bin/python3
/usr/bin/python3 tools/test_mount.py
/usr/bin/python3 tools/test_mc.py
/usr/bin/python3 tools/test_altirra.py --altirra /pfad/Altirra64.exe --density sd
/usr/bin/python3 tools/test_altirra.py --altirra /pfad/Altirra64.exe --density ed
```

Fuer Assembler-Referenztests sind ATASM und py65 erforderlich. Die Altirra-Tests
benoetigen Wine und Altirra (Pfad mit `--altirra` angeben). Sie starten einen
eigenen Wine-Prefix und veraendern keine vorhandene Emulator-Sitzung.
[Architektur](docs/ARCHITECTURE.md) · [Lizenzen/Herkunft](PROVENANCE.md).

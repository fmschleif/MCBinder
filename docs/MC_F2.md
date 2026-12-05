# MCBinder im MC-F2-Menue

Im Projektordner einmal ausfuehren:

```sh
python3 tools/install_mc_menu.py --install --mountpoint /tmp/mcbinder-mnt --drive 1
```

Das ergaenzt `~/.config/mc/menu` und legt eine private Konfiguration unter
`~/.config/mcbinder/mc.json` an. Andere Menueeintraege, insbesondere JoyMC,
bleiben erhalten. Die bisherigen Dateien werden lokal gesichert. Root ist
nicht erforderlich, und der Installer startet keinen Mount oder Diskettenzugriff.
Fuer den automatischen Panelwechsel ergaenzt der Installer ausserdem einen
markierten Block in `~/.bashrc`. Dieser aktiviert sich ausschliesslich in der
Bash-Untershell von MC; vorhandene USR1-Traps werden nicht ersetzt.
**MC nach der Installation einmal beenden und neu starten.** Danach oeffnet
„Laufwerk mounten“ den Mount direkt im gerade aktiven linken oder rechten Panel,
auch wenn das Laufwerk bereits eingebunden ist. Das andere Panel bleibt erhalten.

`whiptail` wird fuer die Dialoge benoetigt (`sudo apt install whiptail`).

Im MC mit **F2** aufrufen:

- **Laufwerk mounten:** D1 bis D8 waehlen, danach nur lesen oder lesen/schreiben.
  Ein aktiver Mount zeigt seine tatsaechliche Laufwerksnummer. Dasselbe Laufwerk
  wird direkt geoeffnet; fuer ein anderes wird der bisherige Mount ausgehaengt.
  Dazu zuerst das Notebook-Panel aktivieren und Kopien/Editoren schliessen.
  Die Auswahl aendert die angesprochene SIO-Adresse, nicht die Nummer am Geraet;
  eine normale 1050 unterstuetzt am Schalter D1 bis D4.
- **Laufwerk aushaengen:** schliesst den Mount.
- **Diskette als ATR sichern:** SD/ED waehlen und Ausgabedatei angeben.
- **ATR vergleichen / schreiben:** Cursor im aktiven Notebook-Panel auf die
  gewuenschte `.atr` setzen, dann F2 und die Aktion waehlen. Die Datei wird direkt
  uebernommen; keine Pfadeingabe. Es gilt die Datei unter dem Cursor, nicht eine
  Mehrfachmarkierung mit Einfg. Vor dem Schreiben ist eine Zielbestaetigung
  wie `D1` erforderlich. Optional kann vorher physisch formatiert werden.
  Der **zusaetzliche Ruecklesetest** ist standardmaessig **Nein**: keine weiteren
  PC-Lesezugriffe nach dem Schreiben. Die Schreibpruefung der 1050 bleibt aktiv.
  **Ja** liest jeden Sektor zusaetzlich zurueck und vergleicht danach die gesamte
  Diskette; das verlaengert den Laufwerksbetrieb deutlich. Ein Vergleich kann
  auch spaeter separat mit „ATR vergleichen“ erfolgen.
- **Formatieren:** Dichte und Quick/Voll waehlen, dann Ziel bestaetigen.
- **Laufwerksstatus:** vier SIO-Statusbytes lesen.
- **Dateikopie abbrechen:** fordert einen Abbruch am sicheren Kontrollpunkt an.

Mit Tab zum Notebook-Panel wechseln; Dateien lassen sich wie gewohnt mit
F5/F6 kopieren/verschieben. Der automatische Wechsel benoetigt MC mit aktivierter
Bash-Untershell (Standard bei `SHELL=/bin/bash mc`). Ohne Untershell oder mit einer
anderen Shell bleibt der manuelle Weg `cd /tmp/mcbinder-mnt` verfuegbar.

Die Tasten werden anhand des vorhandenen Menues gewaehlt; der Installer zeigt
sie an. Es werden keine vorhandenen Tasten ueberschrieben.

## Ganze Disketten bearbeiten

**Zuerst das Notebook-Panel aktivieren** und Kopien/Editoren schliessen.
MC darf nicht mit seinem Arbeitsverzeichnis im Diskettenmount stehen, waehrend
dieser ausgehaengt wird. ATR-Dateien muessen ausserhalb des Mounts liegen.

Die Aktion fragt alles ab und validiert die Eingabedatei, bevor sie den aktiven
Mount schliesst. Sie arbeitet dann exklusiv am Laufwerk und stellt den Mount
nach Erfolg mit dessen urspruenglichem Schreibmodus wieder her. Nach einem
Uebertragungsfehler bleibt er geschlossen; Diskette/Protokoll pruefen und neu
mounten. Es gibt keine automatische Wiederholung eines Schreibauftrags.
Verwaiste Steuer-Sockets nach einem abgebrochenen Prozess werden beim naechsten
Mount automatisch erkannt und entfernt. Aktive Sitzungen werden nicht entfernt.
Protokolle liegen unter `~/.local/state/mcbinder/mc`.

Der F2-Mount bleibt aktiv, bis **Laufwerk aushaengen** gewaehlt wird. Das ist
unabhaengig vom `mcbinder mc`-Launcher, dessen eigener Mount beim Beenden mit
F10 geschlossen wird. Beide Wege nicht gleichzeitig fuer denselben Adapter
verwenden. Der Drucker-IPP-Dienst muss fuer Lotharek-Diskettenzugriff gestoppt sein.

## Entfernen oder offline testen

```sh
python3 tools/install_mc_menu.py --remove --install
```

Entfernt den MCBinder-Menueblock und dessen Bash-Anbindung; die private Konfiguration und Sicherungen
bleiben erhalten. Fuer einen reinen ATR-Test kann beim Installieren
`--image /absoluter/pfad/test.atr` angegeben werden; dann betreffen alle Aktionen
nur diese Datei und oeffnen kein USB-Geraet. Zum Wechsel zur Hardware den
Installer ohne `--image` erneut ausfuehren.

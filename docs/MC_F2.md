# MCBinder im MC-F2-Menue

Im Projektordner einmal ausfuehren:

```sh
python3 tools/install_mc_menu.py --install --mountpoint /tmp/mcbinder-mnt --drive 1
```

Das ergaenzt `~/.config/mc/menu` und legt eine private Konfiguration unter
`~/.config/mcbinder/mc.json` an. Andere Menueeintraege, insbesondere JoyMC,
bleiben erhalten. Die bisherigen Dateien werden lokal gesichert. Root ist
nicht erforderlich, und der Installer startet keinen Mount oder Diskettenzugriff.
`whiptail` wird fuer die Dialoge benoetigt (`sudo apt install whiptail`).

Im MC mit **F2** aufrufen:

- **Laufwerk mounten:** zwischen nur lesen und lesen/schreiben waehlen.
- **Laufwerk aushaengen:** schliesst den Mount.
- **Diskette als ATR sichern:** SD/ED waehlen und Ausgabedatei angeben.
- **ATR vergleichen / schreiben:** ATR auf dem Notebook markieren; Dateipfad
  wird im Dialog vorgeschlagen. Vor dem Schreiben ist eine Zielbestaetigung
  wie `D1` erforderlich. Optional kann vorher physisch formatiert werden.
- **Formatieren:** Dichte und Quick/Voll waehlen, dann Ziel bestaetigen.
- **Laufwerksstatus:** vier SIO-Statusbytes lesen.
- **Dateikopie abbrechen:** fordert einen Abbruch am sicheren Kontrollpunkt an.

Nach dem Mounten im gewuenschten MC-Panel `cd /tmp/mcbinder-mnt` eingeben
(bei abweichendem Mountpunkt diesen verwenden). Mit Tab zum Notebook-Panel
wechseln; Dateien lassen sich dann wie gewohnt mit F5/F6 kopieren/verschieben.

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
Protokolle liegen unter `~/.local/state/mcbinder/mc`.

Der F2-Mount bleibt aktiv, bis **Laufwerk aushaengen** gewaehlt wird. Das ist
unabhaengig vom `mcbinder mc`-Launcher, dessen eigener Mount beim Beenden mit
F10 geschlossen wird. Beide Wege nicht gleichzeitig fuer denselben Adapter
verwenden. Der Drucker-IPP-Dienst muss fuer Lotharek-Diskettenzugriff gestoppt sein.

## Entfernen oder offline testen

```sh
python3 tools/install_mc_menu.py --remove --install
```

Entfernt nur den MCBinder-Menueblock; die private Konfiguration und Sicherungen
bleiben erhalten. Fuer einen reinen ATR-Test kann beim Installieren
`--image /absoluter/pfad/test.atr` angegeben werden; dann betreffen alle Aktionen
nur diese Datei und oeffnen kein USB-Geraet. Zum Wechsel zur Hardware den
Installer ohne `--image` erneut ausfuehren.

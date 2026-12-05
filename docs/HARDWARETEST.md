# Hardware einrichten und pruefen

Benoetigt: Lotharek 10502PC/SIO2PC-USB, 1050, bekannte lesbare SD-Diskette,
optional ED und eine entbehrliche Diskette fuer Schreib-/Formatierungstests.
Die Hardwareabdeckung ist in [TESTING.md](TESTING.md) beschrieben.

1. 1050 direkt an den Adapter anschliessen und einschalten.
   Wird derselbe Adapter auch mit Atari1029PD verwendet, zuerst Druckauftraege
   beenden und `sudo systemctl stop atari1029pd-ipp` ausfuehren.
   Keinen Atari/FujiNet/anderen SIO-Host anschliessen. Laufwerksnummer beachten.
2. `./mcbinder devices` prueft nur sysfs. Genau ein Adapter muss passen.
   Bei mehreren Adaptern `--serial SERIENNUMMER` angeben.
3. `./mcbinder status --drive 1 --execute`: vier Statusbytes muessen zurueckkommen.
   SD/ED, Schreibschutz und Fehlermeldungen mit der eingelegten Diskette abgleichen.
4. `./mcbinder backup erster-test.atr --density sd --drive 1 --execute` und
   `./mcbinder verify erster-test.atr --drive 1 --execute`. Die bekannten Dateien
   im schreibgeschuetzten MC-Mount pruefen und auf Linux kopieren/vergleichen.
5. Erst danach entbehrliche Testdiskette einsetzen: Backup machen, `restore`
   mit `--erase D1` ausfuehren, anschliessend wieder auslesen und binaer
   vergleichen. Dann Datei anlegen, lesen, umbenennen und loeschen.
6. SD/ED-Vollformatierung und Quick-Formatierung getrennt pruefen. Bei jedem
   Fehler stoppen. Eine unklare Schreibantwort wird nicht automatisch wiederholt.

Protokolle liegen unter `logs/`, Datei-Schreibjournale unter
`~/.local/state/mcbinder/journals`. Beide koennen Dateiinhalte enthalten;
nicht ungeprueft veroeffentlichen. Notieren: Adapterrevision, Dichte,
Schreibschutz, ausgefuehrter Befehl, Ergebnis und gegebenenfalls betroffener Sektor.

## USB-Rechte

Bei vorhandener Atari1029PD-Installation verwendet MCBinder dieselben
adapterbezogenen USB-/TTY-Rechte und dieselbe Prozesssperre. Der IPP-Dienst
wird trotzdem explizit gestoppt; er darf den Adapter nicht parallel verwenden.
Bei `Permission denied` keine Diskettenbefehle erneut starten, sondern erst
die Rechte fuer das USB-Geraet und `/dev/ttyUSB…` einrichten. Die
FTDI-Umschaltung benoetigt USB-Rohzugriff, der Datenkanal TTY-Zugriff.
Keine setuid-Binaerdatei und kein pauschales `chmod 666 /dev/…` verwenden.

Beim Wechsel zu einem Drucker mit Atari1029PD den Adapter umstecken, USB neu
verbinden und
`sudo systemctl start atari1029pd-ipp` nur ausfuehren, wenn keine unerwuenschten
Druckauftraege warten. MCBinder startet oder stoppt den Druckdienst nicht selbst.

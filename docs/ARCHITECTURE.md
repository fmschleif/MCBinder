# Aufbau und Testgrenzen

- `lotharek/devices.py`: Adapterauswahl anhand USB-Produkt/Seriennummer.
- `lotharek/transport.py`: gemeinsamer Adapterlock mit Atari1029PD, FTDI-Modus,
  serieller 19200-Baud-Datenkanal und RTS-COMMAND.
- `lotharek/sio.py`: Laufwerksadressen $31..$38; Status $53, Lesen $52,
  Schreiben mit Laufwerkspruefung $57, SD/ED-Format $21/$22. End-around-carry-
  Pruefsummen, ACK/Complete und begrenzte Wartezeiten; keine Wiederholung.
- `lotharek/client.py`: Dateisystem-Schnittstelle mit einzelnen SIO-Anfragen.
  FUSE-Dateioperationen verwenden zusaetzliches Ruecklesen. Bei ATR-Restore ist
  dieses mit `--readback` optional; die Schreibpruefung des Laufwerks bleibt aktiv.
- `core/dos2*.py`, `filesystem.py`, `readonly.py`, `adaptive.py`: Verzeichnisse,
  Allokation, Transaktionsjournale, MyDOS-Unterverzeichnisse und FUSE-Operationen.
- `disk_image.py`: Backup, Vergleich, Restore, Quick-/Vollformatierung.
- `lotharek/image.py`: SD/ED-ATR als deterministisches SIO-Drahtmodell. Die
  Produktions-Framinglogik laeuft unveraendert gegen diesen Ersatzkanal.
- `tools/altirra_backend.py` und `atari/sio_probe.asm`: Testpfad ueber Altirras
  echten OS-SIO-Einsprung $E459. Testet DCB-/SIO-Semantik und Dateisystem,
  nicht den seriellen FTDI-Transport. Ein Test-XEX wird nur im Emulator geladen.
- `atari/atari_read_sector.asm` und zugehoerige Dateien: 6502-Reader-/Writer-
  Testprogramme fuer Formatierung, Pruefsummen, Datenkodierung und Ruecklesen.

Der Direktpfad bevorzugt klare Sektoroperationen gegenueber hoher Geschwindigkeit.
Dateiketten werden sektorweise gelesen und im Dateisystem validiert. Eine
fehlerhafte Uebertragung sperrt die laufende SIO-Sitzung bis zum bewussten
Neustart. Schreibjournale ermoeglichen die Untersuchung, keine zugesicherte
atomare Wiederherstellung einer mechanischen Diskette. Der FUSE-Mount ist
exklusiv; ganze Disketten werden ausserhalb des Mounts bearbeitet.

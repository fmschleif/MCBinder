;===============================================================
; LINK.ASM — 4-Bit-Vollduplex-Datenlink ueber Joystickport 1
; fuer Atari 800/XL/XE, ATasm-Syntax. Einbindbar per .include.
;
; VERKABELUNG (beide Seiten Port 1, ueber Kreuz, GND verbinden!):
;   Pin 1 (Up,   PORTA Bit 0) = CLK_out  --> Pin 3 Gegenseite
;   Pin 2 (Down, PORTA Bit 1) = DATA_out --> Pin 4 Gegenseite
;   Pin 3 (Left, PORTA Bit 2) = CLK_in   <-- Pin 1 Gegenseite
;   Pin 4 (Right,PORTA Bit 3) = DATA_in  <-- Pin 2 Gegenseite
;   Pin 8 (GND)               <-> Pin 8 (GND)
;
; PROTOKOLL: beide Seiten tauschen im Gleichschritt Rahmen
; fester Groesse (70 Bytes, davon 64 Nutzdaten). 4-Phasen-Handshake pro Bit,
; vollstaendig asynchron (keine Timing-Abhaengigkeit).
; CRC-16/XMODEM sichert jeden Rahmen; Quittung (ACK) faehrt
; huckepack im Gegenrahmen; Sender wiederholt seinen Rahmen
; bis er quittiert ist (SNDBLK: Stop-and-Wait ohne Timer).
; SNDMSG nutzt fuer DATA ein Fenster von zwei ausstehenden Rahmen.
;
; RAHMENFORMAT (70 Bytes, CRC ueber Byte 0..67):
;   +0 TYPE (0=IDLE 1=DATA 2=EOT)   +1 SEQ   +2 ACK   +3 LEN
;   +4..+67 Nutzdaten (LEN gueltig, Rest Fuellung)
;   +68 CRC hi   +69 CRC lo
;
; API (alle Routinen: C=1 -> Abbruch durch BREAK-Taste):
;   LNKINIT  A=1: Master (taktgebend, i.d.R. der Sender)
;            A=0: Slave. Richtet PIA-DDR ein, setzt Zaehler.
;   SNDBLK   Aufrufer fuellt TXFRM+0 (TYPE=1), TXFRM+3 (LEN)
;            und TXFRM+4.. (Daten); sendet zuverlaessig.
;   SNDEOT   Ende-Rahmen senden, danach Sitzung zuruecksetzen.
;   RCVBLK   wartet (blockierend) auf naechsten Nutzrahmen.
;            Ergebnis: RXFRM+0=TYPE, +3=LEN, +4..=Daten.
;   RCVEOT   nach empfangenem EOT aufrufen: schiebt eine
;            Quittungsrunde nach und setzt die Sitzung zurueck.
;   LNKRST   Sequenzzaehler auf Anfang.
;   PUTS     Textausgabe (A/X = lo/hi, 0-terminiert), PUTCH
;            Einzelzeichen — kleine Konsolen-Helfer fuer Demos.
;===============================================================

; --- Hardware / OS ---
; Normalbetrieb: echte PIA. Mit  atasm -dEMULINK=1  wird stattdessen
; das Registerfenster des Altirra-Custom-Device "joylink.atdevice"
; bei $D500 benutzt (die PIA-Seite $D3xx kann in Altirra nicht von
; Custom Devices ueberlagert werden, $D5xx schon).
        .if .def EMULINK
PORTA   = $D500         ; JoyLink-Fenster (Altirra Custom Device)
PACTL   = $D502
        .else
PORTA   = $D300         ; PIA Port A (Joystickports 1+2)
PACTL   = $D302         ; PIA Control A (Bit 2: 0=DDR, 1=IO)
        .endif
BRKKEY  = $11           ; OS-Flag: 0 = BREAK gedrueckt
CIOV    = $E456
EOL     = $9B

; --- Leitungsmasken (aus Sicht dieser Maschine) ---
MCLKI   = $04           ; CLK_in   (Bit 2)
MDATI   = $08           ; DATA_in  (Bit 3)
LIDLE   = $03           ; CLK_out=1, DATA_out=1 (Ruhepegel)

; --- Rahmen-Offsets ---
PAYLEN  = 64            ; Nutzdaten pro Rahmen
FTYPE   = 0
FSEQ    = 1
FACK    = 2
FLEN    = 3
FDAT    = 4
FCRC    = FDAT+PAYLEN   ; = 68
FRMLEN  = FCRC+2        ; = 70
TIDLE   = 0
TDATA   = 1
TEOT    = 2
TTURN   = 3            ; Turnaround: Sender gibt die Rolle ab

; --- Zeropage ---
FPTR    = $CB           ; Zeiger fuer CRC
STRPTR  = $CF           ; Zeiger fuer PUTS
TXB     = $D4           ; Schieberegister senden
RXB     = $D5           ; Schieberegister empfangen
CRCH    = $D6
CRCL    = $D7
; Request-Response (SNDMSG/RCVMSG):
MSGADR  = $D8           ; Zeiger auf Nachrichtenpuffer (2)
MSGLN   = $DA           ; Nachrichtenlaenge (2)
MPTR    = $DC           ; Arbeitszeiger (2)
MREM    = $DE           ; verbleibende Bytes beim Senden (2)

;---------------------------------------------------------------
; LNKINIT: Port einrichten. A=1 Master, A=0 Slave.
; Faellt in LNKRST durch.
;---------------------------------------------------------------
LNKINIT sta MASTER
        lda #0
        sta PROGF       ; Fortschritts-Callback standardmaessig aus
        jsr CRCINIT     ; CRC-Tabellen aufbauen (einmalig)
        lda #LIDLE
        sta PORTA       ; Ausgangs-Latch ZUERST auf Ruhepegel,
        lda PACTL       ; damit beim DDR-Umschalten kein 0-Puls
        and #$FB        ; entsteht
        sta PACTL       ; PORTA-Adresse zeigt jetzt aufs DDR
        lda #LIDLE
        sta PORTA       ; Bits 0,1 = Ausgang, Rest = Eingang
        lda PACTL
        ora #$04
        sta PACTL       ; zurueck aufs IO-Register
        lda #LIDLE
        sta PORTA
;---------------------------------------------------------------
; LNKRST: Sequenzzustand auf Sitzungsanfang.
;---------------------------------------------------------------
LNKRST  lda #0
        sta TXSEQ       ; eigene naechste Sequenznummer
        sta EXPECT      ; naechste erwartete Peer-Sequenznummer
        lda #$FF
        sta MYACK       ; "noch nichts uebernommen"
        rts

;---------------------------------------------------------------
; SNDBLK: TXFRM (TYPE/LEN/Daten vom Aufrufer) zuverlaessig
; senden: Rahmen jede Runde wiederholen, bis Gegenseite ihn
; im ACK-Feld quittiert. C=1: BREAK.
;---------------------------------------------------------------
	.local
SNDBLK  lda #0
        sta ACKED
        sta NEWFRM
?loop   jsr BLDTX
        jsr XCHGFRM
        bcs ?err
        jsr CHKRX
        lda ACKED
        beq ?loop
        inc TXSEQ
        clc
        rts
?err    sec
        rts

;---------------------------------------------------------------
; SNDEOT: Ende der Uebertragung senden, Sitzung zuruecksetzen.
;---------------------------------------------------------------
	.local
SNDEOT  lda #TEOT
        sta TXFRM+FTYPE
        lda #0
        sta TXFRM+FLEN
        jsr SNDBLK
        bcs ?err
        jsr LNKRST
        clc
?err    rts

;---------------------------------------------------------------
; RCVBLK: naechsten Nutzrahmen (DATA oder EOT) abwarten.
; Sendet dabei IDLE-Rahmen mit aktuellem ACK. C=1: BREAK.
;---------------------------------------------------------------
	.local
RCVBLK  lda #0
        sta NEWFRM
        sta ACKED
?loop   lda #TIDLE
        sta TXFRM+FTYPE
        lda #0
        sta TXFRM+FLEN
        jsr BLDTX
        jsr XCHGFRM
        bcs ?err
        jsr CHKRX
        lda NEWFRM
        beq ?loop
        clc
        rts
?err    sec
        rts

;---------------------------------------------------------------
; RCVEOT: nach EOT-Empfang eine Quittungsrunde nachschieben
; (der Master wiederholt sein EOT genau so lange, bis er unser
; ACK gesehen hat), dann Sitzung zuruecksetzen.
;---------------------------------------------------------------
	.local
RCVEOT  lda #TIDLE
        sta TXFRM+FTYPE
        lda #0
        sta TXFRM+FLEN
        jsr BLDTX
        jsr XCHGFRM     ; Ergebnis egal, dient nur der Quittung
        jsr LNKRST
        clc
        rts

;---------------------------------------------------------------
; BLDTX: SEQ/ACK/CRC in TXFRM eintragen.
;---------------------------------------------------------------
BLDTX   lda TXSEQ
        sta TXFRM+FSEQ
        lda MYACK
        sta TXFRM+FACK
        lda #<TXFRM
        sta FPTR
        lda #>TXFRM
        sta FPTR+1
        jsr CRCFRM
        lda CRCH
        sta TXFRM+FCRC
        lda CRCL
        sta TXFRM+FCRC+1
        rts

;---------------------------------------------------------------
; CHKRX: RXFRM pruefen und verarbeiten.
;   CRC falsch        -> Rahmen komplett ignorieren
;   ACK == TXSEQ      -> ACKED=1 (unser Rahmen ist angekommen)
;   DATA/EOT, SEQ neu -> uebernehmen, quittieren, NEWFRM=1
;   DATA/EOT Duplikat -> nur erneut quittieren
;---------------------------------------------------------------
	.local
CHKRX   lda #<RXFRM
        sta FPTR
        lda #>RXFRM
        sta FPTR+1
        jsr CRCFRM
        lda CRCH
        cmp RXFRM+FCRC
        bne ?out
        lda CRCL
        cmp RXFRM+FCRC+1
        bne ?out
        lda RXFRM+FACK  ; quittiert die Gegenseite unseren Rahmen?
        cmp TXSEQ
        bne ?noack
        lda #1
        sta ACKED
?noack  lda RXFRM+FTYPE
        beq ?out        ; IDLE: nichts weiter zu tun
        lda RXFRM+FSEQ
        cmp EXPECT
        bne ?dup
        sta MYACK       ; neuer Rahmen: uebernehmen + quittieren
        inc EXPECT
        lda #1
        sta NEWFRM
        rts
?dup    lda EXPECT      ; genau der vorige Rahmen nochmal?
        sec
        sbc #1
        cmp RXFRM+FSEQ
        bne ?out
        sta MYACK       ; Duplikat: nur erneut quittieren
?out    rts

;---------------------------------------------------------------
; XCHGFRM: TXFRM gegen RXFRM tauschen (22 Byte im Gleichschritt).
; Merkt sich den Stackpointer, damit LNKBRK bei BREAK sauber
; hierher zurueckspringen kann ("longjmp"). C=1: abgebrochen.
;---------------------------------------------------------------
	.local
XCHGFRM tsx
        stx FRMSP
        ldy #0
?fl     lda TXFRM,y
        jsr XCHGBYT     ; laesst Y unangetastet
        sta RXFRM,y
        iny
        cpy #FRMLEN
        bne ?fl
        clc
        rts

;---------------------------------------------------------------
; XCHGBYT: 1 Byte tauschen. A = Sendebyte -> A = Empfangsbyte.
; LSB zuerst. Benutzt A,X; Y bleibt erhalten.
; Wartet notfalls unbegrenzt — BREAK-Taste bricht sauber ab.
;---------------------------------------------------------------
	.local
XCHGBYT sta TXB
        lda #0
        sta RXB
        ldx #8
        lda MASTER
        beq XBSLAVE

; --- Master: gibt den Takt vor -------------------------------
?mbit   lsr TXB         ; C = Sendebit
        lda #0
        rol a           ; A = Sendebit
        asl a           ; auf DATA_out-Position, CLK_out = 0
        sta PORTA       ; Phase 1: Daten anlegen, CLK -> 0
?mw1    lda PORTA
        and #MCLKI
        beq ?mgo1       ; Slave-CLK = 0 -> weiter
        lda BRKKEY
        bne ?mw1
        jmp LNKBRK
?mgo1
        lda PORTA
        and #MDATI      ; Empfangsbit isolieren
        cmp #1          ; C = Empfangsbit
        ror RXB         ; von oben einschieben (LSB zuerst)
        lda #LIDLE
        sta PORTA       ; Phase 3: CLK (und DATA) freigeben
?mw2    lda PORTA
        and #MCLKI
        bne ?mgo2       ; Slave-CLK wieder 1 -> weiter
        lda BRKKEY
        bne ?mw2
        jmp LNKBRK
?mgo2
        dex
        bne ?mbit
        lda RXB
        rts

; --- Slave: folgt dem Takt des Masters -----------------------
	.local
XBSLAVE
?sbit
?sw1    lda PORTA
        and #MCLKI
        beq ?sgo1       ; Master-CLK = 0 -> weiter
        lda BRKKEY
        bne ?sw1
        jmp LNKBRK
?sgo1
        lda PORTA
        and #MDATI
        cmp #1          ; C = Empfangsbit
        ror RXB
        lsr TXB         ; C = eigenes Sendebit
        lda #0
        rol a
        asl a
        sta PORTA       ; Phase 2: eigenes Bit anlegen, CLK -> 0
?sw2    lda PORTA
        and #MCLKI
        bne ?sgo2       ; Master hebt CLK wieder an -> weiter
        lda BRKKEY
        bne ?sw2
        jmp LNKBRK
?sgo2
        lda #LIDLE
        sta PORTA       ; Phase 4: Ruhepegel
        dex
        bne ?sbit
        lda RXB
        rts

;---------------------------------------------------------------
; LNKBRK: BREAK gedrueckt — Leitungen in Ruhe, Stack auf den
; XCHGFRM-Aufrufer zuruecksetzen, mit C=1 dorthin zurueckkehren.
;---------------------------------------------------------------
LNKBRK  lda #$80
        sta BRKKEY      ; BREAK-Flag quittieren
        lda #LIDLE
        sta PORTA
        ldx FRMSP
        txs
        sec
        rts

;---------------------------------------------------------------
; CRCFRM: CRC-16/XMODEM (Polynom $1021, Start 0) ueber FCRC
; Bytes ab (FPTR). Ergebnis in CRCH/CRCL. Tabellenbasiert,
; ~30 Takte/Byte:   crc = (crc << 8) ^ tab[(crc >> 8) ^ byte]
;---------------------------------------------------------------
	.local
CRCFRM  lda #0
        sta CRCH
        sta CRCL
        ldy #0
?nxby   lda (FPTR),y
        eor CRCH
        tax
        lda CRCL
        eor CRCHI,x
        sta CRCH
        lda CRCLO,x
        sta CRCL
        iny
        cpy #FCRC
        bne ?nxby
        rts

;---------------------------------------------------------------
; CRCINIT: 2x256-Byte-CRC-Tabelle zur Laufzeit erzeugen
; (Eintrag i = bitweises CRC von i<<8). Einmalig bei LNKINIT.
;---------------------------------------------------------------
	.local
CRCINIT ldx #0
?ti     stx CRCH        ; crc = i << 8
        lda #0
        sta CRCL
        ldy #8
?tb     asl CRCL
        rol CRCH
        bcc ?tn
        lda CRCH
        eor #$10
        sta CRCH
        lda CRCL
        eor #$21
        sta CRCL
?tn     dey
        bne ?tb
        lda CRCH
        sta CRCHI,x
        lda CRCL
        sta CRCLO,x
        inx
        bne ?ti
        rts

;---------------------------------------------------------------
; Konsolen-Helfer fuer die Demoprogramme
;---------------------------------------------------------------
; PUTS: 0-terminierten Text ausgeben. A=lo, X=hi der Adresse.
	.local
PUTS    sta STRPTR
        stx STRPTR+1
?psl    ldy #0
        lda (STRPTR),y
        beq ?psd
        jsr PUTCH
        inc STRPTR
        bne ?psl
        inc STRPTR+1
        jmp ?psl
?psd    rts

; PUTCH: Zeichen in A auf den Bildschirm (IOCB 0, E:).
PUTCH   pha
        lda #$0B        ; PUT CHARACTERS
        sta $0342
        lda #0
        sta $0348       ; Laenge 0 -> Zeichen kommt aus A
        sta $0349
        pla
        ldx #0
        jmp CIOV

;===============================================================
; REQUEST-RESPONSE MIT TURNAROUND-MARKE
;
; Fuer Protokolle, bei denen die Senderolle innerhalb einer Sitzung
; wechselt (z.B. Dateimanager: Atari fragt, Notebook antwortet).
;
; Kernidee gegen auseinanderlaufende Sequenzzaehler: Der aktive
; Sender schickt nach seinen DATA-Rahmen einen TTURN-Rahmen und
; wartet auf dessen Quittung (wie ein normaler Block). ERST nach
; der bestaetigten Quittung ruft er LNKRST und wird passiv. Die
; Gegenseite empfaengt den TTURN, quittiert ihn, ruft LNKRST und
; wird aktiv. Weil LNKRST auf BEIDEN Seiten an denselben
; quittierten Rahmen gekoppelt ist, koennen die Zaehler nicht
; auseinanderlaufen.
;
; Aufrufkonvention:
;   MSGADR (ZP, 2 Byte) -> Zeiger auf den Nachrichtenpuffer
;   MSGLN  (ZP, 2 Byte) -> Laenge (bei SNDMSG Eingabe, bei RCVMSG
;                          Ausgabe)
;   SNDMSG: sendet MSGLN Bytes ab (MSGADR), dann TTURN. C=1: BREAK.
;   RCVMSG: empfaengt bis TTURN in (MSGADR), setzt MSGLN. C=1: BREAK.
;===============================================================

;---------------------------------------------------------------
; SNDMSG: Nachricht senden (aktive Rolle), dann Turnaround.
;---------------------------------------------------------------
        .local
; Window of two DATA frames. MPTR/MREM and TXSEQ always identify the
; oldest unacknowledged bytes/sequence. PCOUNT is 0..2; payload stays in
; the caller's immutable message buffer until acknowledged.
SNDMSG  lda MSGADR
        sta MPTR
        lda MSGADR+1
        sta MPTR+1
        lda MSGLN
        sta MREM
        lda MSGLN+1
        sta MREM+1
        lda #0
        sta PCOUNT
?loop   lda MREM
        ora MREM+1
        bne ?data
        jmp ?turn
?data   lda #0
        sta POFF
        lda PCOUNT
        cmp #2
        bcs ?prepare       ; full window: retransmit oldest
        cmp #0
        beq ?new
        lda MREM+1
        bne ?second
        lda MREM
        cmp #65
        bcc ?prepare       ; only the final outstanding block remains
?second lda #64
        sta POFF
?new    inc PCOUNT
?prepare
        lda MPTR
        clc
        adc POFF
        sta FPTR
        lda MPTR+1
        adc #0
        sta FPTR+1
        lda MREM
        sec
        sbc POFF
        sta PLEN
        lda MREM+1
        sbc #0
        bne ?full
        lda PLEN
        cmp #64
        bcc ?length
?full   lda #64
?length sta TXFRM+FLEN
        tay
        dey
?copy   lda (FPTR),y
        sta TXFRM+FDAT,y
        dey
        bpl ?copy
        lda #TDATA
        sta TXFRM+FTYPE
        ; BLDTX uses TXSEQ. Temporarily select the second sequence,
        ; then restore the oldest sequence before checking the ACK.
        lda TXSEQ
        sta PSEQ
        lda POFF
        beq ?build
        inc TXSEQ
?build  jsr BLDTX
        lda PSEQ
        sta TXSEQ
        jsr XCHGFRM
        bcc ?received
        sec
        rts
?received
        lda #<RXFRM
        sta FPTR
        lda #>RXFRM
        sta FPTR+1
        jsr CRCFRM
        lda CRCH
        cmp RXFRM+FCRC
        bne ?retry
        lda CRCL
        cmp RXFRM+FCRC+1
        bne ?retry
        ; Only an empty IDLE with valid CRC can cumulatively ACK data.
        lda RXFRM+FTYPE
        ora RXFRM+FLEN
        bne ?retry
        lda RXFRM+FACK
        sec
        sbc TXSEQ
        beq ?ackone
        cmp #1
        bne ?retry
        lda PCOUNT
        cmp #2
        bne ?retry
        jsr PIPEADVANCE
?ackone jsr PIPEADVANCE
?retry  jmp ?loop
?turn   lda #TTURN
        sta TXFRM+FTYPE
        lda #0
        sta TXFRM+FLEN
        jsr SNDBLK          ; turn only after ALL payload is acknowledged
        bcs ?brk
        jsr LNKRST
        clc
?brk    rts

        .local
PIPEADVANCE
        lda MREM+1
        bne ?full
        lda MREM
        cmp #64
        bcc ?len
?full   lda #64
?len    sta PLEN
        clc
        adc MPTR
        sta MPTR
        bcc ?remaining
        inc MPTR+1
?remaining
        lda MREM
        sec
        sbc PLEN
        sta MREM
        lda MREM+1
        sbc #0
        sta MREM+1
        inc TXSEQ
        dec PCOUNT
        jsr PROGUPD
        rts

;---------------------------------------------------------------
; RCVMSG: Nachricht empfangen (passive Rolle), bis Turnaround.
;---------------------------------------------------------------
        .local
RCVMSG  lda #0
        sta MSGLN
        sta MSGLN+1
        lda MSGADR
        sta MPTR
        lda MSGADR+1
        sta MPTR+1
?loop   jsr RCVBLK      ; naechsten Rahmen (DATA oder TTURN)
        bcs ?brk
        lda RXFRM+FTYPE
        cmp #TTURN
        beq ?turn
        lda RXFRM+FLEN
        beq ?loop       ; leerer Rahmen
        ; RXFRM+FDAT (FLEN) nach (MPTR)
        ldy #0
?cp     lda RXFRM+FDAT,y
        sta (MPTR),y
        iny
        cpy RXFRM+FLEN
        bne ?cp
        ; MPTR += FLEN
        lda RXFRM+FLEN
        clc
        adc MPTR
        sta MPTR
        bcc ?n1
        inc MPTR+1
?n1     ; MSGLN += FLEN
        lda RXFRM+FLEN
        clc
        adc MSGLN
        sta MSGLN
        bcc ?pg
        inc MSGLN+1
?pg     jsr PROGUPD     ; Fortschrittsanzeige (falls aktiv)
        jmp ?loop
?turn   ; TTURN empfangen: RCVBLK hat ihn schon quittiert
        ; (im naechsten XCHG-Zyklus). Eine Quittungsrunde nachschieben,
        ; damit der Sender unser ACK sicher sieht, dann LNKRST.
        jsr RCVEOTQ     ; quittiert + LNKRST
        clc
        rts
?brk    sec
        rts

;---------------------------------------------------------------
; RCVEOTQ: wie RCVEOT (Quittungsrunde + LNKRST), aber ohne den
; TIDLE-Typ zu erzwingen — nutzt den aktuellen MYACK-Stand.
;---------------------------------------------------------------
RCVEOTQ lda #TIDLE
        sta TXFRM+FTYPE
        lda #0
        sta TXFRM+FLEN
        jsr BLDTX
        jsr XCHGFRM
        jsr LNKRST
        rts

;---------------------------------------------------------------
; PROGUPD: optionaler Fortschritts-Callback pro Block. Ist PROGF=0
; (Standard), passiert nichts. Sonst wird ueber PROGVEC gesprungen;
; der Callback kehrt per RTS hierher zurueck. MSGLN/MREM stehen zur
; Verfuegung (Gesamt/Rest), um z.B. einen Balken zu zeichnen.
;---------------------------------------------------------------
        .local
PROGUPD lda PROGF
        beq ?dn
        jmp (PROGVEC)
?dn     rts

;---------------------------------------------------------------
; Zustand und Rahmenpuffer (uninitialisiert, kein Dateiinhalt)
;---------------------------------------------------------------
        .align 2        ; Basis gerade -> PROGVEC (=Basis+8) nie auf $xxFF
                        ; (6502 JMP-(indirekt) Seitengrenzen-Bug)
TXSEQ   = *
MYACK   = *+1
EXPECT  = *+2
ACKED   = *+3
NEWFRM  = *+4
MASTER  = *+5
FRMSP   = *+6
PROGF   = *+7           ; !=0 -> Fortschritts-Callback aktiv
PROGVEC = *+8           ; Callback-Adresse (2 Byte)
        *= *+10
PCOUNT  = *
POFF    = *+1
PLEN    = *+2
PSEQ    = *+3
        *= *+4
TXFRM   = *
        *= *+FRMLEN
RXFRM   = *
        *= *+FRMLEN
CRCHI   = *
        *= *+256
CRCLO   = *
        *= *+256

; Standalone D1:-D8: bridge; writes only in WRITEENABLE build. Atari remains physical MASTER.
; Application messages are JM requests/replies from README.md.
; Uses original launcher link unchanged; no DOS or resident loader required.
        *= $2000
START   lda #<BANNER
        ldx #>BANNER
        jsr PUTS
        lda #1
        jsr LNKINIT
LOOP    lda #<WAITTEXT
        ldx #>WAITTEXT
        jsr PUTS
        jsr REQUEST
        bcs STOP
        lda #<READTEXT
        ldx #>READTEXT
        jsr PUTS
        jsr HANDLE
        lda #<SENDTEXT
        ldx #>SENDTEXT
        jsr PUTS
        lda #<REPLY
        sta MSGADR
        lda #>REPLY
        sta MSGADR+1
        lda REPLYLEN
        sta MSGLN
        lda REPLYLEN+1
        sta MSGLN+1
        .if .def PAYLOADRLE
        jsr CP_PREPARE
        .endif
        jsr SNDMSG
        bcc LOOP
STOP    rts

; Bounded 16-bit receiver: at most 7 + 8*128 = 1031 request bytes.
REQUEST lda #0
        sta SEEN
        sta BAD
        sta RXCOUNT
        sta RXCOUNT+1
        ldx #6
CLEAR   sta REQUESTBUF,x
        dex
        bpl CLEAR
RXLOOP  jsr RCVBLK
        bcc RXFRAME
        rts
RXFRAME
        lda RXFRM+FTYPE
        cmp #TTURN
        beq RXTURN
        cmp #TDATA
        bne RXBAD
        lda RXFRM+FLEN
        beq RXBAD
        cmp #65
        bcs RXBAD
        clc
        adc RXCOUNT
        sta RXEND
        lda RXCOUNT+1
        adc #0
        sta RXEND+1
        cmp #4
        bcc RXFIT
        bne RXBAD
        lda RXEND
        cmp #8
        bcs RXBAD
RXFIT   clc
        lda #<REQUESTBUF
        adc RXCOUNT
        sta FPTR
        lda #>REQUESTBUF
        adc RXCOUNT+1
        sta FPTR+1
        ldy #0
RXCOPY  lda RXFRM+FDAT,y
        sta (FPTR),y
        iny
        cpy RXFRM+FLEN
        bne RXCOPY
        lda RXEND
        sta RXCOUNT
        lda RXEND+1
        sta RXCOUNT+1
        lda #1
        sta SEEN
        jmp RXLOOP
RXBAD   lda #1
        sta BAD
        jmp RXLOOP
RXTURN  jsr RCVEOTQ
        bcs RXEXIT
        .if .def PAYLOADRLE
        jsr CP_REQUEST
        .endif
        lda REQUESTBUF+2
        cmp #10
        beq RXREADLENGTH
        cmp #14
        beq RXBATCHLENGTH
        cmp #8
        beq RXBATCHLENGTH
        lda RXCOUNT+1
        bne RXBADLENGTH
        lda RXCOUNT
        cmp #6
        beq RXLENGTHOK
        cmp #134
        beq RXWRITECOUNT
RXBADLENGTH
        lda #1
        sta BAD
        clc
        rts
RXWRITECOUNT
        lda REQUESTBUF+2
        cmp #7
        beq RXWRITEOK
        cmp #4
        bne RXBADLENGTH
RXWRITEOK
        clc
        rts
RXLENGTHOK
        lda REQUESTBUF+2
        cmp #7
        beq RXBADLENGTH
        cmp #4
        beq RXBADLENGTH
        clc
RXEXIT  rts
RXREADLENGTH
        lda RXCOUNT+1
        bne RXBADLENGTH
        lda RXCOUNT
        cmp #7
        bne RXBADLENGTH
        clc
        rts
RXBATCHLENGTH
        lda REQUESTBUF+6
        beq RXBADLENGTH
        cmp #9
        bcs RXBADLENGTH
        lsr a
        sta RXEND+1
        lda #7
        bcc RXBATCHLOW
        ora #$80
RXBATCHLOW
        cmp RXCOUNT
        bne RXBADLENGTH
        lda RXEND+1
        cmp RXCOUNT+1
        bne RXBADLENGTH
        clc
        rts

HANDLE  lda #7
        sta REPLYLEN
        lda #0
        sta REPLYLEN+1
        sta CHAINMODE
        lda #1
        sta BLOCKS
        lda #$4A
        sta REPLY
        lda #$4D
        sta REPLY+1
        lda #$81
        sta REPLY+2
        lda REQUESTBUF+4
        sta REPLY+4
        lda REQUESTBUF+5
        sta REPLY+5
        lda #0
        sta REPLY+6
        lda #$7E
        sta REPLY+3
        lda BAD
        bne HANDLEREJECT
        lda SEEN
        beq HANDLEREJECT
        lda REQUESTBUF
        cmp #$4A
        bne HANDLEREJECT
        lda REQUESTBUF+1
        cmp #$4D
        bne HANDLEREJECT
        jmp HANDLEVALID
HANDLEREJECT rts
HANDLEVALID
        .if .def PAYLOADRLE
        lda REQUESTBUF+2
        cmp #16
        bne CP_NOTCAPS
        jmp CP_CAPS
CP_NOTCAPS
        .endif
        lda REQUESTBUF+2
        cmp #15
        bne NOTFORMAT
        .if .def WRITEENABLE
        jmp FORMATDISK
        .else
        rts
        .endif
NOTFORMAT
        lda REQUESTBUF+2
        cmp #12
        bne NOTDRIVESTATUS
        .if .def WRITEENABLE
        jmp DRIVESTATUS
        .else
        rts
        .endif
NOTDRIVESTATUS
        lda REQUESTBUF+2
        cmp #14
        beq DISPATCHBATCH
        cmp #8
        bne NOTBATCHWRITE
DISPATCHBATCH
        .if .def WRITEENABLE
        jmp BATCHWRITE
        .else
        rts
        .endif
NOTBATCHWRITE
        cmp #9
        bne NOTCAPS
        .if .def WRITEENABLE
        jmp WRITERCAPS
        .else
        rts
        .endif
NOTCAPS cmp #7
        beq DISPATCHWRITE
        cmp #4
        bne READCOMMAND
DISPATCHWRITE
        .if .def WRITEENABLE
        jmp WRITECOMMAND
        .else
        jmp DONE
        .endif
READCOMMAND
        cmp #13
        bne NOTDIRECTORYHASH
        jmp DIRECTORYHASH
NOTDIRECTORYHASH
        cmp #6
        bne OLDREAD
        jmp HASHCOMMAND
OLDREAD cmp #11
        bne NOTCHAINHASH
        lda #$8B
        sta REPLY+2
        jmp CHAINSETUP
NOTCHAINHASH cmp #10
        bne LEGACYREAD
        jmp VARIABLEREAD
LEGACYREAD cmp #5
        beq METACOMMAND
        cmp #1
        beq CHECKDRIVE
        cmp #3
        beq CHAINCOMMAND
        cmp #2
        bne DONE
        lda #$82
        sta REPLY+2
        lda #8
        sta BLOCKS
        ; Eight consecutive sectors must not wrap past $FFFF.
        lda REQUESTBUF+5
        cmp #$FF
        bne CHECKDRIVE
        lda REQUESTBUF+4
        cmp #$F9
        bcs DONE
        jmp CHECKDRIVE
METACOMMAND
        lda #$85
        sta REPLY+2
        bne CHAINSETUP
CHAINCOMMAND
        lda #$83
        sta REPLY+2
CHAINSETUP
        lda #1
        sta CHAINMODE
        lda #64
        sta BLOCKS
CHECKDRIVE
        lda REQUESTBUF+3
        cmp #1
        bcc DONE
        cmp #9
        bcs DONE
        lda REQUESTBUF+4
        ora REQUESTBUF+5
        beq DONE
        jmp READSECTOR
DONE    rts

; Command 10 reads 1..8 consecutive sectors; reject wrapping ranges.
VARIABLEREAD
        lda #$8A
        sta REPLY+2
        lda REQUESTBUF+6
        beq DONE
        cmp #9
        bcs DONE
        sta BLOCKS
        sec
        sbc #1
        clc
        adc REQUESTBUF+4
        lda REQUESTBUF+5
        adc #0
        bcs DONE
        jmp CHECKDRIVE

; Command 6 hashes VTOC + directory, always sectors 360..368.
HASHCOMMAND
        lda #$86
        sta REPLY+2
        lda REQUESTBUF+4
        cmp #$68
        bne HASHBAD
        lda REQUESTBUF+5
        cmp #1
        bne HASHBAD
        lda #9
        sta BLOCKS
        jmp CHECKDRIVE
HASHBAD rts

; Command 13 hashes exactly eight consecutive directory sectors. It is read
; only, supports 16-bit MyDOS locations and must not wrap beyond $FFFF.
DIRECTORYHASH
        lda #$8D
        sta REPLY+2
        lda REQUESTBUF+5
        cmp #$FF
        bne DIRECTORYHASHOK
        lda REQUESTBUF+4
        cmp #$F9
        bcs HASHBAD
DIRECTORYHASHOK
        lda #8
        sta BLOCKS
        jmp CHECKDRIVE

; Fill every DCB byte. Only SIO command 'R' exists in this program.
READSECTOR
        lda #<(REPLY+7)
        sta BUFPTR
        lda #>(REPLY+7)
        sta BUFPTR+1
        lda REQUESTBUF+4
        sta SECTORNO
        lda REQUESTBUF+5
        sta SECTORNO+1
READNEXT
        lda CHAINMODE
        beq VALIDSECTOR
        ; Standard DOS chain: only 4..1023, excluding VTOC/directory.
        lda SECTORNO+1
        cmp #4
        bcs BADCHAINSECTOR
        cmp #0
        bne CHECKRESERVED
        lda SECTORNO
        cmp #4
        bcc BADCHAINSECTOR
CHECKRESERVED
        lda SECTORNO+1
        cmp #1
        bne VALIDSECTOR
        lda SECTORNO
        cmp #$68
        bcc VALIDSECTOR
        cmp #$71
        bcc BADCHAINSECTOR
        jmp VALIDSECTOR
BADCHAINSECTOR
        jmp CHAININVALID
VALIDSECTOR
        ldx #11
DCBCOPY lda DCBTEMPLATE,x
        sta $0300,x
        dex
        bpl DCBCOPY
        lda REQUESTBUF+3
        sta $0301
        lda BUFPTR
        sta $0304
        lda BUFPTR+1
        sta $0305
        lda SECTORNO
        sta $030A
        lda SECTORNO+1
        sta $030B
        jsr $E459
        lda $0303
        cmp #1
        beq SIOOK
        jmp SIOERROR
SIOOK
        lda CHAINMODE
        beq NORMALBLOCK
        inc REPLY+6
        ; Link pointer is set AFTER SIO, which may use zero page.
        lda BUFPTR
        sta FPTR
        lda BUFPTR+1
        sta FPTR+1
        ldy #125
        lda (FPTR),y
        and #3
        sta SECTORNO+1
        iny
        lda (FPTR),y
        sta SECTORNO
        ora SECTORNO+1
        bne NORMALBLOCK
        jmp CHAINSUCCESS
NORMALBLOCK
        dec BLOCKS
        beq READSUCCESS
        clc
        lda BUFPTR
        adc #128
        sta BUFPTR
        bcc NEXTSECTOR
        inc BUFPTR+1
NEXTSECTOR
        lda CHAINMODE
        bne NEXTCHAIN
        inc SECTORNO
        bne NEXTCHAIN
        inc SECTORNO+1
NEXTCHAIN
        jmp READNEXT
READSUCCESS
        lda #0
        sta REPLY+3
        lda CHAINMODE
        bne CHAINSUCCESS
        lda REQUESTBUF+2
        cmp #13
        beq DIRECTORYHASHRESULT
        cmp #6
        bne NOTHASH
DIRECTORYHASHRESULT
        jmp HASHRESULT
NOTHASH cmp #10
        beq VARIABLESUCCESS
        cmp #2
        beq BATCHSUCCESS
        lda #128
        sta REPLY+6
        lda #135
        sta REPLYLEN
        rts
VARIABLESUCCESS
        lda REQUESTBUF+6
        sta REPLY+6
        jmp CHAINSUCCESS
BATCHSUCCESS
        lda #8
        sta REPLY+6     ; sector count, NOT a byte length for $82
        lda #7
        sta REPLYLEN
        lda #4         ; 7 + 1024 = $0407
        sta REPLYLEN+1
        rts

CHAININVALID
        lda #$7D
        jmp SAVESTATUS
CHAINSUCCESS
        lda #0
        sta REPLY+3
        lda REQUESTBUF+2
        cmp #11
        bne NOTCHAINHASHRESULT
        jmp HASHRESULT
NOTCHAINHASHRESULT cmp #5
        beq COMPACT
        ; length = 7 + count*128, up to $2007.
        lda REPLY+6
        lsr a
        sta REPLYLEN+1
        lda #7
        bcc CHAINLENGTH
        ora #$80
CHAINLENGTH
        sta REPLYLEN
        rts
; Command 5 returns only each sector's three trailer bytes. Linux validates
; ownership, chain length, loops and byte counts using the normal DOS decoder.
COMPACT lda #<(REPLY+132)
        sta FPTR
        lda #>(REPLY+132)
        sta FPTR+1
        lda #<(REPLY+7)
        sta MSGADR
        lda #>(REPLY+7)
        sta MSGADR+1
        lda REPLY+6
        sta BLOCKS
        lda #7
        sta REPLYLEN
        lda #0
        sta REPLYLEN+1
COMPNEXT
        ldy #0
COMPBYTE
        lda (FPTR),y
        sta (MSGADR),y
        iny
        cpy #3
        bne COMPBYTE
        clc
        lda FPTR
        adc #128
        sta FPTR
        bcc COMPDST
        inc FPTR+1
COMPDST clc
        lda MSGADR
        adc #3
        sta MSGADR
        bcc COMPLEN
        inc MSGADR+1
COMPLEN clc
        lda REPLYLEN
        adc #3
        sta REPLYLEN
        dec BLOCKS
        bne COMPNEXT
        rts

; CRC-32/ISO-HDLC, reflected polynomial $EDB88320, init/final xor $FFFFFFFF.
; Hash 1024 directory bytes, 1152 root metadata bytes or up to 64 chain sectors.
; Byte-table update: crc = (crc >> 8) ^ table[(crc ^ byte) & $FF].
; Same checksum and byte order as the original bitwise implementation.
; Never a cryptographic authentication tag.
HASHRESULT
        lda #$FF
        ldx #3
HASHCRCINIT sta HASHCRC,x
        dex
        bpl HASHCRCINIT
        lda #<(REPLY+7)
        sta FPTR
        lda #>(REPLY+7)
        sta FPTR+1
        lda REQUESTBUF+2
        cmp #11
        beq HASHCHAINLENGTH
        cmp #13
        beq HASHDIRECTORYLENGTH
        lda #$80
        bne HASHFIXEDLENGTH
HASHDIRECTORYLENGTH
        lda #0
HASHFIXEDLENGTH
        sta HASHCRCLEFT
        lda #4
        sta HASHCRCLEFT+1
        jmp HASHCRCBYTE
HASHCHAINLENGTH
        lda REPLY+6
        lsr a
        sta HASHCRCLEFT+1
        lda #0
        ror a
        sta HASHCRCLEFT
HASHCRCBYTE ldy #0
        lda (FPTR),y
        eor HASHCRC
        tax
        lda HASHCRC+1
        eor HASHCRCT0,x
        sta HASHCRC
        lda HASHCRC+2
        eor HASHCRCT1,x
        sta HASHCRC+1
        lda HASHCRC+3
        eor HASHCRCT2,x
        sta HASHCRC+2
        lda HASHCRCT3,x
        sta HASHCRC+3
        inc FPTR
        bne HASHCRCDEC
        inc FPTR+1
HASHCRCDEC  lda HASHCRCLEFT
        bne HASHCRCLOW
        dec HASHCRCLEFT+1
HASHCRCLOW  dec HASHCRCLEFT
        lda HASHCRCLEFT
        ora HASHCRCLEFT+1
        bne HASHCRCBYTE
        ldx #3
HASHCRCOUT  lda HASHCRC,x
        eor #$FF
        sta REPLY+7,x
        dex
        bpl HASHCRCOUT
        lda REQUESTBUF+2
        cmp #11
        beq HASHOUTPUTLENGTH
        lda #4
        sta REPLY+6
HASHOUTPUTLENGTH
        lda #11
        sta REPLYLEN
        lda #0
        sta REPLYLEN+1
        rts

SIOERROR
        cmp #0
        bne SAVESTATUS
        lda #$7F
SAVESTATUS
        sta REPLY+3
        lda #0
        sta REPLY+6
        sta REPLYLEN+1
        lda #7
        sta REPLYLEN
        rts
        .if .def WRITEENABLE
; Command 15: explicit 1050 physical format, $21 SD or $22 ED.
; No DOS metadata is synthesized here; host initializes or restores the image.
FORMATDISK
        lda #$8F
        sta REPLY+2
        lda RXCOUNT+1
        bne FORMATINVALID
        lda RXCOUNT
        cmp #6
        bne FORMATINVALID
        lda REQUESTBUF+3
        cmp #1
        bcc FORMATINVALID
        cmp #9
        bcs FORMATINVALID
        lda REQUESTBUF+5
        bne FORMATINVALID
        lda REQUESTBUF+4
        cmp #$21
        beq FORMATVALID
        cmp #$22
        bne FORMATINVALID
FORMATVALID
        ldx #11
FORMATDCB
        lda DCBTEMPLATE,x
        sta $0300,x
        dex
        bpl FORMATDCB
        lda REQUESTBUF+3
        sta $0301
        lda REQUESTBUF+4
        sta $0302
        lda #128
        sta $0306
        lda #0
        sta $030A
        sta $030B
        ; Sentinel prevents an absent bad-sector list from looking successful.
        sta REPLY+7
        sta REPLY+8
        jsr $E459
        lda $0303
        cmp #1
        beq FORMATCHECK
        jmp SIOERROR
FORMATCHECK
        lda REPLY+7
        and REPLY+8
        cmp #$FF
        beq FORMATOK
        lda #$7B
        sta REPLY+3
        rts
FORMATOK
        lda #0
        sta REPLY+3
FORMATINVALID rts

; Command 12: read the four-byte SIO $53 status; no disk write.
DRIVESTATUS
        lda #$8C
        sta REPLY+2
        lda RXCOUNT+1
        bne STATUSINVALID
        lda RXCOUNT
        cmp #6
        bne STATUSINVALID
        lda REQUESTBUF+3
        cmp #1
        bcc STATUSINVALID
        cmp #9
        bcs STATUSINVALID
        ldx #11
STATUSDCB
        lda DCBTEMPLATE,x
        sta $0300,x
        dex
        bpl STATUSDCB
        lda REQUESTBUF+3
        sta $0301
        lda #$53
        sta $0302
        lda #<(REPLY+7)
        sta $0304
        lda #>(REPLY+7)
        sta $0305
        lda #4
        sta $0308
        lda #0
        sta $0309
        sta $030A
        sta $030B
        jsr $E459
        lda $0303
        cmp #1
        beq STATUSOK
        jmp SIOERROR
STATUSOK
        lda #0
        sta REPLY+3
        lda #4
        sta REPLY+6
        lda #11
        sta REPLYLEN
STATUSINVALID rts

; Writer commands 4/7: 128-byte SD/ED sectors 4..1024 (no boot sectors).
WRITECOMMAND
        lda REQUESTBUF+2
        ora #$80
        sta REPLY+2
        lda RXCOUNT
        cmp #134
        bne WRITEINVALID
        lda REQUESTBUF+3
        cmp #1
        bcc WRITEINVALID
        cmp #9
        bcs WRITEINVALID
        lda REQUESTBUF+5
        cmp #5
        bcs WRITEINVALID
        cmp #0
        bne WRITEHIGH
        lda REQUESTBUF+4
        cmp #4
        bcc WRITEINVALID
WRITEHIGH
        lda REQUESTBUF+5
        cmp #4
        bne WRITEVALID
        lda REQUESTBUF+4
        cmp #1
        bcs WRITEINVALID
        jmp WRITEVALID
WRITEINVALID rts
WRITEVALID
        ldx #11
WRITEDCB
        lda DCBTEMPLATE,x
        sta $0300,x
        dex
        bpl WRITEDCB
        lda REQUESTBUF+3
        sta $0301
        lda #$57       ; SIO write WITH drive verification
        sta $0302
        lda #$80       ; computer -> device
        sta $0303
        lda #<(REQUESTBUF+6)
        sta $0304
        lda #>(REQUESTBUF+6)
        sta $0305
        lda REQUESTBUF+4
        sta $030A
        lda REQUESTBUF+5
        sta $030B
        jsr $E459
        lda $0303
        cmp #1
        beq WRITEOK
        jmp SIOERROR
WRITEOK
        lda REQUESTBUF+2
        cmp #7
        bne WRITEPLAIN
        ; Read through SIO again, then compare with the original request in RAM.
        jsr READSECTOR
        lda REPLY+3
        bne LOCALDONE
        ldx #0
LOCALCMP
        lda REPLY+7,x
        cmp REQUESTBUF+6,x
        bne LOCALMISMATCH
        inx
        cpx #128
        bne LOCALCMP
        beq LOCALDONE
LOCALMISMATCH
        lda #$7C
        sta REPLY+3
LOCALDONE
        lda #0
        sta REPLY+6
        sta REPLYLEN+1
        lda #7
        sta REPLYLEN
        rts
WRITEPLAIN lda #0
        sta REPLY+3
WRITEDONE
        rts
 ; Read-only capability probe (writer build only).
WRITERCAPS
        lda #$89
        sta REPLY+2
        lda REQUESTBUF+3
        cmp #1
        bcc CAPDONE
        cmp #9
        bcs CAPDONE
        lda #0
        sta REPLY+3
        lda #15
        sta REPLY+6
CAPDONE rts

; Command 8: 1..8 consecutive DATA sectors only. All ranges are validated
; before the first write. Reply: JM 88 status start-lo start-hi completed
; requested failed-lo failed-hi. A failed current sector is uncertain.
BATCHWRITE
        lda REQUESTBUF+2
        ora #$80
        sta REPLY+2
        lda #10
        sta REPLYLEN
        lda #0
        sta REPLY+6
        sta REPLY+8
        sta REPLY+9
        lda REQUESTBUF+6
        sta REPLY+7
        beq BATCHINVALID
        cmp #9
        bcs BATCHINVALID
        sta BLEFT
        lda REQUESTBUF+3
        cmp #1
        bcc BATCHINVALID
        cmp #9
        bcs BATCHINVALID
        jsr BRESETSECTOR
BVALIDLOOP
        jsr BVALIDDATA
        bcs BATCHINVALID
        inc BSECTOR
        bne BVALIDNEXT
        inc BSECTOR+1
BVALIDNEXT
        dec BLEFT
        bne BVALIDLOOP
        jsr BRESETSECTOR
        lda REQUESTBUF+6
        sta BLEFT
        lda #<(REQUESTBUF+7)
        sta BSPTR
        lda #>(REQUESTBUF+7)
        sta BSPTR+1
        jmp BWRITENEXT
BATCHINVALID rts
BRESETSECTOR
        lda REQUESTBUF+4
        sta BSECTOR
        lda REQUESTBUF+5
        sta BSECTOR+1
        rts
BVALIDDATA
        lda REQUESTBUF+2
        cmp #14
        bne FILEDATAONLY
        lda BSECTOR
        ora BSECTOR+1
        beq BDATAFAIL
        lda BSECTOR+1
        cmp #4
        bcc BDATAOK
        bne BDATAFAIL
        lda BSECTOR
        cmp #17
        bcc BDATAOK
        bcs BDATAFAIL
FILEDATAONLY
        lda BSECTOR+1
        cmp #4
        bcs BDATAFAIL
        cmp #0
        bne BDATAHIGH
        lda BSECTOR
        cmp #4
        bcc BDATAFAIL
BDATAHIGH
        lda BSECTOR+1
        cmp #1
        bne BDATAOK
        lda BSECTOR
        cmp #$68
        bcc BDATAOK
        cmp #$71
        bcc BDATAFAIL

BDATAOK clc
        rts
BDATAFAIL sec
        rts
BDCBCOPY
        ldx #11
BDCBCOPYLOOP
        lda DCBTEMPLATE,x
        sta $0300,x
        dex
        bpl BDCBCOPYLOOP
        lda REQUESTBUF+3
        sta $0301
        lda BSECTOR
        sta $030A
        lda BSECTOR+1
        sta $030B
        rts
BWRITENEXT
        jsr BDCBCOPY
        lda #$57
        sta $0302
        lda #$80
        sta $0303
        lda BSPTR
        sta $0304
        lda BSPTR+1
        sta $0305
        jsr $E459
        lda $0303
        cmp #1
        bne BSIOFAIL
        jsr BDCBCOPY
        lda #<(REPLY+16)
        sta $0304
        lda #>(REPLY+16)
        sta $0305
        jsr $E459
        lda $0303
        cmp #1
        bne BSIOFAIL
        ; Reset zero-page pointer after SIO, as SIO may clobber it.
        lda BSPTR
        sta FPTR
        lda BSPTR+1
        sta FPTR+1
        ldy #0
BCOMPARE
        lda (FPTR),y
        cmp REPLY+16,y
        bne BMISMATCH
        iny
        cpy #128
        bne BCOMPARE
        inc REPLY+6
        dec BLEFT
        beq BATCHOK
        clc
        lda BSPTR
        adc #128
        sta BSPTR
        bcc BINCSECTOR
        inc BSPTR+1
BINCSECTOR
        inc BSECTOR
        bne BMORE
        inc BSECTOR+1
BMORE   jmp BWRITENEXT
BATCHOK lda #0
        sta REPLY+3
        rts
BMISMATCH
        lda #$7C
BSIOFAIL
        cmp #0
        bne BFAILSTATUS
        lda #$7F
BFAILSTATUS
        sta REPLY+3
        lda BSECTOR
        sta REPLY+8
        lda BSECTOR+1
        sta REPLY+9
        rts
BANNER  .byte "JOYMC WRITER 15",$9B,0
        .else
BANNER  .byte "JOYMC CHAIN READER 15",$9B,0
        .endif
WAITTEXT .byte "WAITING FOR REQUEST",$9B,0
READTEXT .byte "REQUEST RECEIVED - WORKING",$9B,0
SENDTEXT .byte "SENDING REPLY",$9B,0
DCBTEMPLATE
        .byte $31,1,$52,$40
        .word REPLY+7
        .byte 7,0,128,0,0,0
SEEN    .byte 0
BAD     .byte 0
RXCOUNT .word 0
RXEND .word 0
REQUESTBUF *= *+1031
REPLYLEN .word 7
BLOCKS .byte 1
CHAINMODE .byte 0
BUFPTR .word 0
SECTORNO .word 0
HASHCRC .byte 0,0,0,0
HASHCRCLEFT .word 0
BSECTOR .word 0
BSPTR .word 0
BLEFT .byte 0
        .if .def PAYLOADRLE
        ; Reserve raw-envelope headroom without copying the reply payload.
        *= *+6
        .endif
REPLY   *= *+8199
        .include "link.asm"
        .include "crc32_table.inc"
        .if .def PAYLOADRLE
        .include "payload_support.asm"
        .endif
        *= $02E0
        .word START

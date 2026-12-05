; Optional payload codec, GPL-3.0-only. Independent of the fixed-frame link.
; Standalone experiment: input $6006, scratch $9000..$B01F, origin $5400.
; R_INTEGRATED: input REPLY, six header bytes before it, scratch $7000..$901F.
; Input length R_LENGTH=1..8199; R_POLICY=0 full, nonzero sampled attempt.
; Output: R_OUTPUT/R_WIRELEN, carry clear. Carry set for invalid length.
; Envelope: 'JR', version=1, mode=0(raw)/1(RLE), original length little endian.
; RLE: $90,count,value for runs 4..255; $90,0 for literal $90.
; Other bytes are literal. Encoded form is used only if strictly smaller.
; Reserves $E0..$E5. The source remains immutable for the raw fallback.
        .if .def R_INTEGRATED
R_INPUT = REPLY
R_RAWBASE = REPLY-6
R_DEST = $7000
        .else
R_INPUT = $6006
R_RAWBASE = $6000
R_DEST = $9000
        *= $5400
        .endif
R_ENCODE
        lda R_LENGTH
        ora R_LENGTH+1
        beq R_BAD
        lda R_LENGTH+1
        cmp #$20
        bcc R_VALID
        bne R_BAD
        lda R_LENGTH
        cmp #8
        bcc R_VALID
R_BAD   sec
        rts
R_VALID lda R_POLICY
        beq R_START
        jsr R_SAMPLE
        bcs R_START
        jmp R_RAW
R_START lda #<R_INPUT
        sta $E0
        lda #>R_INPUT
        sta $E1
        lda #<(R_DEST+6)
        sta $E2
        lda #>(R_DEST+6)
        sta $E3
        lda R_LENGTH
        sta R_LEFT
        clc
        adc #<(R_DEST+6)
        sta R_LIMIT
        lda R_LENGTH+1
        sta R_LEFT+1
        adc #>(R_DEST+6)
        sta R_LIMIT+1
R_NEXT  ldy #0
        lda ($E0),y
        sta R_VALUE
        lda #1
        sta R_RUN
R_SCAN  lda R_RUN
        cmp #255
        beq R_TOKEN
        ldx R_LEFT+1
        bne R_PEEK
        cmp R_LEFT
        beq R_TOKEN
R_PEEK  tay
        lda ($E0),y
        cmp R_VALUE
        bne R_TOKEN
        inc R_RUN
        bne R_SCAN
R_TOKEN lda R_RUN
        cmp #4
        bcc R_LITERAL
        lda #$90
        jsr R_PUT
        lda R_RUN
        jsr R_PUT
        lda R_VALUE
        jsr R_PUT
        jmp R_CONSUME
R_LITERAL
        ldx R_RUN
R_LITLOOP
        lda R_VALUE
        jsr R_PUT
        cmp #$90
        bne R_LITNEXT
        lda #0
        jsr R_PUT
R_LITNEXT
        dex
        bne R_LITLOOP
R_CONSUME
        ; Stop immediately once compression cannot beat the raw payload.
        lda $E3
        cmp R_LIMIT+1
        bcc R_ADVANCE
        bne R_RAW
        lda $E2
        cmp R_LIMIT
        bcs R_RAW
R_ADVANCE
        clc
        lda $E0
        adc R_RUN
        sta $E0
        bcc R_SUB
        inc $E1
R_SUB   sec
        lda R_LEFT
        sbc R_RUN
        sta R_LEFT
        lda R_LEFT+1
        sbc #0
        sta R_LEFT+1
        ora R_LEFT
        beq R_PACKED
        jmp R_NEXT
R_PACKED
        lda #<R_DEST
        sta $E4
        lda #>R_DEST
        sta $E5
        sec
        lda $E2
        sbc #<R_DEST
        sta R_WIRELEN
        lda $E3
        sbc #>R_DEST
        sta R_WIRELEN+1
        lda #1
        bne R_HEADER
R_RAW   lda #<R_RAWBASE
        sta $E4
        lda #>R_RAWBASE
        sta $E5
        clc
        lda R_LENGTH
        adc #6
        sta R_WIRELEN
        lda R_LENGTH+1
        adc #0
        sta R_WIRELEN+1
        lda #0
R_HEADER
        ldy #3
        sta ($E4),y
        lda #$4A
        ldy #0
        sta ($E4),y
        lda #$52
        iny
        sta ($E4),y
        lda #1
        iny
        sta ($E4),y
        ldy #4
        lda R_LENGTH
        sta ($E4),y
        iny
        lda R_LENGTH+1
        sta ($E4),y
        lda $E4
        sta R_OUTPUT
        lda $E5
        sta R_OUTPUT+1
        clc
        rts
R_PUT   ldy #0
        sta ($E2),y
        inc $E2
        bne R_PUTDONE
        inc $E3
R_PUTDONE
        rts
; Optional conservative gate: three 64-byte samples, >=64 equal neighbours
; out of 189 comparisons. Skip blocks below 1024 bytes. This is a heuristic,
; not a compression guarantee; full fallback remains mandatory.
R_SAMPLE
        lda R_LENGTH+1
        cmp #4
        bcs R_SAMPLESTART
        clc
        rts
R_SAMPLESTART
        lda #0
        sta R_MATCHES
        lda #<R_INPUT
        sta $E0
        lda #>R_INPUT
        sta $E1
        jsr R_PROBE
        lda R_LENGTH+1
        lsr a
        sta $E1
        lda R_LENGTH
        ror a
        clc
        adc #<R_INPUT
        sta $E0
        lda $E1
        adc #>R_INPUT
        sta $E1
        jsr R_PROBE
        clc
        lda R_LENGTH
        adc #<(R_INPUT-64)
        sta $E0
        lda R_LENGTH+1
        adc #>(R_INPUT-64)
        sta $E1
        jsr R_PROBE
        lda R_MATCHES
        cmp #64
        rts
R_PROBE ldy #0
        lda ($E0),y
        sta R_PREVIOUS
        iny
R_PROBELOOP
        lda ($E0),y
        cmp R_PREVIOUS
        bne R_PROBENEXT
        inc R_MATCHES
R_PROBENEXT
        sta R_PREVIOUS
        iny
        cpy #64
        bne R_PROBELOOP
        rts
R_LENGTH .word 0
R_POLICY .byte 0
R_OUTPUT .word 0
R_WIRELEN .word 0
R_LEFT .word 0
R_LIMIT .word 0
R_VALUE .byte 0
R_RUN .byte 0
R_MATCHES .byte 0
R_PREVIOUS .byte 0

R_END = *

; Experimental window-two Atari -> notebook response sender. GPL-3.0-only.
; New WRITE_WINDOW opcode $14; requires the matching experimental peer.
; Uses compact client's immutable TXWIRE, parser, CRC and four-phase byte loop.
; CBUFFER/CLENGTH/CADDRESS as C_WRITE; CLENGTH 1..8199 in this experiment.
C_WRITE_WINDOW
        jsr C_SETUP
        bcc W2INIT
        rts
W2INIT  lda #$14
        sta REQUESTKIND
        sta PENDING
        lda #0
        sta W2PHASE
        sta W2OUT
        sta W2FINAL
W2LOOP  jsr PUMP
        bcc W2RX
        jmp CFAIL
W2RX    lda RXREADY
        bne W2PACKET
        jmp W2SCHEDULE
W2PACKET
        lda #0
        sta RXREADY
        jsr MATCH
        bcc W2MATCHED
        jmp W2SCHEDULE
W2MATCHED
        lda RXRAW
        cmp #$40
        bne W2ERROR
        jmp PEERRESET
W2ERROR cmp #$7F
        bne W2RESULT
        jmp REMOTEERROR
W2RESULT cmp #$22
        bne W2READY
        lda W2FINAL
        beq W2FAIL
        lda PAYCOUNT
        cmp #1
        bne W2FAIL
        lda RXRAW+8
        bne W2FAIL
        jmp DRAIN
W2FAIL  jmp CFAIL
W2READY lda W2PHASE
        bne W2ACK
        lda RXRAW
        cmp #$32
        beq W2STARTDATA
        jmp W2SCHEDULE
W2STARTDATA
        lda #1
        sta W2PHASE
        jsr W2PROGRESS
        jmp W2SCHEDULE
W2ACK   lda RXRAW
        cmp #$31
        beq W2NAK
        cmp #$30
        beq W2ACKTYPE
        jmp W2SCHEDULE
W2ACKTYPE
        lda PAYCOUNT
        beq W2ACKEMPTY
        jmp W2SCHEDULE
W2ACKEMPTY
        lda RXRAW+7
        sec
        sbc EXPECT
        cmp W2OUT
        bcc W2ACKRANGE
        jmp W2SCHEDULE
W2ACKRANGE
        clc
        adc #1
        sta W2ACKS
W2ADV   jsr W2CHUNK
        jsr ADVANCE
        inc EXPECT
        dec W2OUT
        dec W2ACKS
        bne W2ADV
        jsr W2PROGRESS
        jmp W2SCHEDULE
W2NAK   lda PAYCOUNT
        beq W2NAKEMPTY
        jmp W2SCHEDULE
W2NAKEMPTY
        lda RXRAW+7
        sec
        sbc EXPECT
        cmp W2OUT
        bcc W2NAKRANGE
        jmp W2SCHEDULE
W2NAKRANGE
        inc RETRIES
        lda RETRIES
        cmp #4
        bcc W2NAKREPLAY
        jmp CFAIL
W2NAKREPLAY
        lda #0
        sta W2OUT
W2SCHEDULE
        lda TXPOS
        cmp TXSIZE
        beq W2TXEMPTY
        jmp W2TIME
W2TXEMPTY
        lda W2PHASE
        bne W2ACTIVE
        jmp W2TIME
W2ACTIVE
        lda W2OUT
        cmp #2
        bcc W2SPACE
        jmp W2TIME
W2SPACE
        lda REMAIN
        ora REMAIN+1
        bne W2NONEMPTY
        jmp CFAIL
W2NONEMPTY
        ; Retain oldest buffer position in $E0; encode the next outstanding block.
        lda $E0
        sta $E2
        lda $E1
        sta $E3
        jsr W2CHUNK
        lda W2OUT
        beq W2BUILD
        lda REMAIN+1
        bne W2SECOND
        lda REMAIN
        cmp #65
        bcs W2SECOND
        jmp W2TIME
W2SECOND
        clc
        lda $E2
        adc #64
        sta $E2
        bcc W2SECONDCHUNK
        inc $E3
W2SECONDCHUNK
        lda REMAIN+1
        bne W2BUILD
        lda REMAIN
        sec
        sbc #64
        cmp #65
        bcs W2BUILD
        sta CHUNK
W2BUILD lda EXPECT
        sta W2OLDEST
        clc
        adc W2OUT
        sta EXPECT
        lda #$12
        sta REQUESTKIND
        lda REMAIN+1
        bne W2QUEUE
        lda W2OUT
        beq W2LASTCHECK
        lda REMAIN
        sec
        sbc #64
        jmp W2LASTSIZE
W2LASTCHECK
        lda REMAIN
W2LASTSIZE
        cmp #65
        bcs W2QUEUE
        lda #$13
        sta REQUESTKIND
        lda #1
        sta W2FINAL
W2QUEUE lda REQUESTKIND
        sta PENDING
        jsr BUILD
        lda W2OLDEST
        sta EXPECT
        inc W2OUT
W2TIME  jsr DEADLINE
        bcc W2AGAIN
        lda RETRIES
        cmp #4
        bcs W2FAILJUMP
        lda W2PHASE
        bne W2REPLAY
        lda #$14
        sta PENDING
        jmp W2LOOP
W2REPLAY
        lda #0
        sta W2OUT
W2AGAIN jmp W2LOOP
W2FAILJUMP jmp CFAIL
W2PROGRESS
        lda #0
        sta IDLELO
        sta IDLEHI
        sta RETRIES
        rts
W2CHUNK lda #64
        ldx REMAIN+1
        bne W2CHUNKSET
        lda REMAIN
        cmp #65
        bcc W2CHUNKSET
        lda #64
W2CHUNKSET
        sta CHUNK
        rts
W2PHASE .byte 0
W2OUT   .byte 0
W2FINAL .byte 0
W2OLDEST .byte 0
W2ACKS  .byte 0

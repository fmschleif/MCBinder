; Optional JR1 support. Requests explicitly flag each read reply ($80 RLE,
; $C0 sampled RLE). No persistent compression mode survives a request.
CP_REQUEST
        lda REQUESTBUF+2
        and #$C0
        sta CPFLAGS
        beq CP_OK
        and #$80
        beq CP_BAD
        lda REQUESTBUF+2
        and #$3F
        cmp #1
        beq CP_ALLOW
        cmp #2
        beq CP_ALLOW
        cmp #3
        beq CP_ALLOW
        cmp #5
        beq CP_ALLOW
        cmp #6
        beq CP_ALLOW
        cmp #10
        beq CP_ALLOW
        cmp #11
        beq CP_ALLOW
        cmp #13
        bne CP_BAD
CP_ALLOW
        sta REQUESTBUF+2
CP_OK   clc
        rts
CP_BAD  lda #1
        sta BAD
        lda #0
        sta CPFLAGS
        clc
        rts
CP_CAPS lda #$90
        sta REPLY+2
        lda #0
        sta REPLY+3
        lda #6
        sta REPLY+6
        lda #13
        sta REPLYLEN
        ldx #5
CP_CAPCOPY
        lda CP_DESCRIPTOR,x
        sta REPLY+7,x
        dex
        bpl CP_CAPCOPY
        rts
CP_PREPARE
        lda CPFLAGS
        beq CP_RETURN
        and #$40
        sta R_POLICY
        lda REPLYLEN
        sta R_LENGTH
        lda REPLYLEN+1
        sta R_LENGTH+1
        jsr R_ENCODE
        bcs CP_RETURN
        lda R_OUTPUT
        sta MSGADR
        lda R_OUTPUT+1
        sta MSGADR+1
        lda R_WIRELEN
        sta MSGLN
        lda R_WIRELEN+1
        sta MSGLN+1
CP_RETURN
        rts
CPFLAGS .byte 0
CP_DESCRIPTOR .byte "JR",1,3,$07,$20
R_INTEGRATED = 1
        .include "rle_payload.asm"

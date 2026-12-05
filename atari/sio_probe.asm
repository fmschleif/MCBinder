; MCBinder test-only DCB mailbox. No joystick bridge is used.
; $600 command flag (1=request,0=done), $601 command, $602 drive,
; $603/$604 AUX, $605 result, $606 alive, $800 128-byte payload.
        *= $2000
START   lda #$a5
        sta $606
IDLE    lda $600
        cmp #1
        bne IDLE
        lda #$31
        sta $300
        lda $602
        sta $301
        lda $601
        sta $302
        lda #$40
        ldx $601
        cpx #$57
        bne DIRSET
        lda #$80
DIRSET  sta $303
        lda #0
        sta $304
        sta $309
        sta $307
        lda #8
        sta $305
        lda #180
        sta $306
        lda #128
        ldx $601
        cpx #$53
        bne LENSET
        lda #4
LENSET  sta $308
        lda $603
        sta $30a
        lda $604
        sta $30b
        jsr $e459
        lda $303
        sta $605
        lda $607
        sta $608
        lda #0
        sta $600
        jmp IDLE
        *= $2e0
        .word START

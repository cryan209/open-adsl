; SHOWTIME PTM-TC extension. One octet per X word. Addresses in hex.
; The board posts a frame at E000, its size at D000, the requested
; TX codeword count at D003 and received codeword count at D004.
; D001/D002 hold TX cursor/remaining. D005/D006 hold RX cursor/CRC.
; D007 publishes RX length. D008 counts rejected frames.
; R4 indexes the octet reversal table. R6 is reserved for long jumps.

    move #>$d600,r4
    move #>$d400,r1
    move x:>$d000,b
    tst b
    jeq @tx_next
    move #>$e000,r0
    move #>$ffff,a
tx_crc:
    move x:(r0)+,x0
    jsr @crc
    sub #<$1,b
    jne @tx_crc
    eor #>$ffff,a
    move a1,b
    and #>$ff,a
    move a1,x:(r0)+
    lsr #$8,b
    move b1,x:(r0)
    move x:>$d000,b
    ; Remaining = size + 2 TC-CRC octets - 63 start fields.
    sub #<$3d,b
    move b1,x:>$d002
    clr a
    move a,x:>$d000
    move #>$e000,r0
    ; Bit-reversed F0 and S on the bearer, followed by 63 octets.
    move #>$f,x0
    move x0,x:(r1)+
    move #>$a,x0
    move x0,x:(r1)+
    move #>$3f,b
    jmp @tx_copy

tx_next:
    move x:>$d003,b
    tst b
    jeq @rx_start
    move x:>$d002,b
    tst b
    jeq @idle
    move x:>$d001,r0
    cmp #>$ffff,b
    jne @tx_size
    clr b
tx_size:
    cmp #>$40,b
    jlt @tx_end
    sub #>$40,b
    move b1,x:>$d002
    move #>$f0,x0
    move x0,x:(r1)+
    move #>$40,b
tx_copy:
    move x:(r0)+,n4
    move x:(r4+n4),x0
    move x0,x:(r1)+
    sub #<$1,b
    jne @tx_copy
    move r0,x:>$d001
    move x:>$d002,b
    tst b
    jne @tx_done
    ; Exactly full data word requires a following C(0).
    move #>$ffff,x0
    move x0,x:>$d002
    jmp @tx_done

idle:
    move #>$f,x0
    move x0,x:(r1)+
    move #>$40,a
    jmp @pad
tx_end:
    move #>$f,x0
    move x0,x:(r1)+
    move #>$d700,r5
    move b1,n5
    move x:(r5+n5),x0
    move x0,x:(r1)+
    move #>$3f,a
    sub b,a
    move #>$0,x0
    move x0,x:>$d002
    tst b
    jeq @pad
tail:
    move x:(r0)+,n4
    move x:(r4+n4),x0
    move x0,x:(r1)+
    sub #<$1,b
    jne @tail
pad:
    tst a
    jeq @tx_done
    move #>$0,x0
zeros:
    move x0,x:(r1)+
    sub #<$1,a
    jne @zeros
tx_done:
    move x:>$d003,b
    sub #<$1,b
    move b1,x:>$d003
    jmp @tx_next

rx_start:
    move #>$d100,r2
rx_next:
    move x:>$d004,b
    tst b
    jeq @done
    sub #<$1,b
    move b1,x:>$d004
    move r2,a
    add #>$41,a
    move a1,x:>$d009
    move x:(r2)+,a
    move x:>$d005,r3
    move r3,b
    cmp #>$f0,a
    jeq @rx_full
    cmp #>$f,a
    jne @reject
    tst b
    jeq @control
    move x:(r2)+,n5
    move #>$d800,r5
    move x:(r5+n5),b
    cmp #>$3f,b
    jgt @reject
    jsr @consume
    move x:>$d006,a
    cmp #>$f0b8,a
    jne @reject
    move r3,a
    sub #>$f002,a
    cmp #>$40,a
    jlt @reject
    cmp #>$5ee,a
    jgt @reject
    move a1,x:>$d007
    clr a
    move a,x:>$d005
control:
    move x:>$d009,b
    move r2,a
    sub a,b
    jeq @rx_next
    move x:(r2)+,a
    tst a
    jeq @control
    cmp #>$a,a
    jne @reject
    move #>$f000,r3
    move #>$ffff,x0
    move x0,x:>$d006
    sub #<$1,b
    jmp @rx_data
rx_full:
    tst b
    jeq @reject
    ; Bound the receive cursor even on an endless sequence of data words.
    cmp #>$f5b0,b
    jgt @reject
    move #>$40,b
rx_data:
    jsr @consume
    move r3,x:>$d005
    jmp @rx_next
consume:
    tst b
    jeq @return
    move x:>$d006,a
octet:
    move x:(r2)+,n4
    move x:(r4+n4),x0
    move x0,x:(r3)+
    jsr @crc
    sub #<$1,b
    jne @octet
    move a1,x:>$d006
return:
    rts
reject:
    clr a
    move a,x:>$d005
    move x:>$d008,a
    add #<$1,a
    move a1,x:>$d008
    move x:>$d009,r2
    jmp @rx_next
done:
    rts

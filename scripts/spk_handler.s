    .text
    # entry (after stock prologue jalr t0,122(tp)): a0=handle, a1=req frame, a2=resp buf
    addi    sp, sp, -8          # balance stock tail's "addi sp,sp,8"
    mv      s0, a2              # s0 = response buffer (saved/restored by prologue/epilogue)
    # --- response header ---
    li      a5, 0x55
    sb      a5, 0(s0)
    li      a5, 0xAA
    sb      a5, 1(s0)
    li      a5, 8
    sb      a5, 2(s0)           # payload length
    sb      zero, 3(s0)
    lbu     a5, 4(a1)           # main (=5)
    sb      a5, 4(s0)
    lbu     a5, 5(a1)           # sub (=1)
    sb      a5, 5(s0)
    lbu     a5, 6(a1)           # cmd (=2)
    andi    a5, a5, 0x0f
    ori     a5, a5, 0x50        # -> 0x52
    sb      a5, 6(s0)
    lbu     a3, 7(a1)           # code_l = action (0/1/2)
    sb      a3, 7(s0)
    lbu     a5, 8(a1)           # code_h (echo)
    sb      a5, 8(s0)
    # --- read 3.5mm jack: a4 = [0x648] & 0x100 ---
    lw      a4, 1608(zero)      # 0x648
    andi    a4, a4, 0x100       # a4!=0 => NO headphone ; a4==0 => headphone inserted
    seqz    a5, a4              # flags bit0 = headphone present (a4==0)
    # --- action dispatch ---
    li      a2, 2
    beq     a3, a2, .Ldo_off
    li      a2, 1
    beq     a3, a2, .Ldo_on
    j       .Lstore             # STATUS (0) or any other: no GPIO write
.Ldo_off:
    lui     a2, 0x2             # 0x2000 (bit13)
    sw      a2, 1536(zero)      # 0x600 AMP_MUTE
    ori     a5, a5, 4           # bit2 = OFF executed
    j       .Lstore
.Ldo_on:
    beqz    a4, .Lstore         # headphone inserted -> never drive speakers
    lui     a2, 0x2
    sw      a2, 1540(zero)      # 0x604 AMP_UNMUTE
    ori     a5, a5, 2           # bit1 = ON executed
.Lstore:
    sb      a5, 9(s0)           # data_l = flags
    sb      zero, 10(s0)        # data_h = 0
    # fall through (padded with c.nop) to stock tail at 0x1002efa0

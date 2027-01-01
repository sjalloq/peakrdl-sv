"""Cocotb behavioural tests for peakrdl-sv generated periph32_reg_top."""

from __future__ import annotations

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

ADDR_TXDATA = 0x00
ADDR_RXDATA = 0x04
ADDR_STATUS = 0x08
ADDR_BAUDDIV = 0x0C
ADDR_IRQ_EN = 0x10
ADDR_UNMAPPED = 0x14
ADDR_SCRATCH = 0x18
ADDR_HW_WR_TEST = 0x1C


async def init_and_reset(dut) -> None:
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst.value = 0  # ActiveLowSync
    dut.reg_we.value = 0
    dut.reg_re.value = 0
    dut.reg_addr.value = 0
    dut.reg_wdata.value = 0
    dut.hw2reg.value = 0
    for _ in range(4):
        await RisingEdge(dut.clk)
    dut.rst.value = 1
    await RisingEdge(dut.clk)


async def reg_write(dut, addr: int, data: int) -> int:
    dut.reg_addr.value = addr
    dut.reg_wdata.value = data
    dut.reg_we.value = 1
    dut.reg_re.value = 0
    await ReadOnly()
    err = int(dut.reg_err.value)
    await RisingEdge(dut.clk)
    dut.reg_we.value = 0
    return err


async def reg_read(dut, addr: int) -> tuple[int, int]:
    dut.reg_addr.value = addr
    dut.reg_we.value = 0
    dut.reg_re.value = 1
    await ReadOnly()
    err = int(dut.reg_err.value)
    data = int(dut.reg_rdata.value)
    await RisingEdge(dut.clk)
    dut.reg_re.value = 0
    return data, err


@cocotb.test()
async def test_resets_and_rw(dut) -> None:
    await init_and_reset(dut)

    # Check non-zero reset values.
    val, err = await reg_read(dut, ADDR_BAUDDIV)
    assert err == 0 and val == 868
    val, err = await reg_read(dut, ADDR_SCRATCH)
    assert err == 0 and val == 0x12345678

    # Write and read back RW and sw=rw/hw=na registers.
    assert await reg_write(dut, ADDR_BAUDDIV, 100) == 0
    val, err = await reg_read(dut, ADDR_BAUDDIV)
    assert err == 0 and val == 100

    assert await reg_write(dut, ADDR_SCRATCH, 0xCAFEBABE) == 0
    val, err = await reg_read(dut, ADDR_SCRATCH)
    assert err == 0 and val == 0xCAFEBABE


@cocotb.test()
async def test_unmapped_offset_error(dut) -> None:
    await init_and_reset(dut)

    # Read from gap at 0x14 asserts reg_err.
    _, err = await reg_read(dut, ADDR_UNMAPPED)
    assert err == 1

    # Write to gap at 0x14 asserts reg_err and does not disturb neighbours.
    assert await reg_write(dut, ADDR_UNMAPPED, 0xDEADBEEF) == 1
    val, err = await reg_read(dut, ADDR_BAUDDIV)
    assert err == 0 and val == 868
    val, err = await reg_read(dut, ADDR_SCRATCH)
    assert err == 0 and val == 0x12345678


@cocotb.test()
async def test_external_registers(dut) -> None:
    await init_and_reset(dut)

    # External WO TXDATA: SW write drives q and pulses qe.
    # Packed reg2hw layout (MSB -> LSB):
    #   txdata: q[7:0], qe (9 bits)
    #   rxdata: re (1 bit)
    #   bauddiv: q[15:0] (16 bits)
    #   irq_en: tx_en.q (1), rx_en.q (1), rx_en.qe (1) (3 bits)
    #   hw_wr_test: q[7:0], qe (9 bits)
    # Total = 38 bits.
    # txdata.q = [37:30], txdata.qe = [29], rxdata.re = [28],
    # hw_wr_test.q = [8:1], hw_wr_test.qe = [0].
    dut.reg_addr.value = ADDR_TXDATA
    dut.reg_wdata.value = 0x5A
    dut.reg_we.value = 1
    dut.reg_re.value = 0
    await ReadOnly()
    assert int(dut.reg_err.value) == 0
    r2h = int(dut.reg2hw.value)
    assert ((r2h >> 30) & 0xFF) == 0x5A
    assert ((r2h >> 29) & 0x1) == 1
    await RisingEdge(dut.clk)
    dut.reg_we.value = 0

    # External RO RXDATA: SW read pulses re and returns hw2reg.rxdata.d.
    # Packed hw2reg layout (MSB -> LSB):
    #   rxdata: d[7:0] (8 bits)
    #   status: framing_err(d,de=2), rx_overrun(d,de=2), rx_valid(d=1), tx_full(d=1) (6 bits)
    #   hw_wr_test: d[7:0], de (9 bits)
    # Total = 23 bits.
    # rxdata.d = [22:15], status.framing_err = [14:13], status.rx_overrun = [12:11],
    # status.rx_valid = [10], status.tx_full = [9], hw_wr_test.d = [8:1], hw_wr_test.de = [0].
    dut.hw2reg.value = 0xA3 << 15
    dut.reg_addr.value = ADDR_RXDATA
    dut.reg_re.value = 1
    await ReadOnly()
    assert int(dut.reg_err.value) == 0
    assert int(dut.reg_rdata.value) == 0xA3
    assert ((int(dut.reg2hw.value) >> 28) & 0x1) == 1
    await RisingEdge(dut.clk)
    dut.reg_re.value = 0


@cocotb.test()
async def test_w1c_and_hw_write_no_qe(dut) -> None:
    await init_and_reset(dut)

    # Hardware sets rx_overrun (d=1, de=1 at bits [12:11]) and writes hw_wr_test = 0x42 (de=1).
    dut.hw2reg.value = (0b11 << 11) | (0x42 << 1) | 1
    await ReadOnly()
    # Critical bug-fix check: hardware write (de=1) must NOT pulse qe!
    assert (int(dut.reg2hw.value) & 0x1) == 0
    await RisingEdge(dut.clk)
    dut.hw2reg.value = 0
    await RisingEdge(dut.clk)

    val, err = await reg_read(dut, ADDR_HW_WR_TEST)
    assert err == 0 and val == 0x42

    # SW write 0 to W1C bit leaves rx_overrun set; SW write 1 clears it.
    val, err = await reg_read(dut, ADDR_STATUS)
    assert err == 0 and (val & 0x4) == 0x4
    assert await reg_write(dut, ADDR_STATUS, 0x0) == 0
    val, err = await reg_read(dut, ADDR_STATUS)
    assert err == 0 and (val & 0x4) == 0x4
    assert await reg_write(dut, ADDR_STATUS, 0x4) == 0
    val, err = await reg_read(dut, ADDR_STATUS)
    assert err == 0 and (val & 0x4) == 0x0

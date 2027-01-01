"""End-to-end pytest suite for peakrdl-sv: generation, Slang/Verilator lint, and cocotb sim."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
DATA_DIR = REPO_ROOT / "src" / "peakrdl_sv" / "data"
REGRESSION_RDL = REPO_ROOT / "tests" / "regressions" / "addrmap.rdl"
SLANG_WAIVERS = TESTS_DIR / "slang_waivers.toml"
VERILATOR_WAIVERS = TESTS_DIR / "verilator_waivers.vlt"

SUBREG_FILES = [
    DATA_DIR / "rdl_subreg_pkg.sv",
    DATA_DIR / "rdl_subreg_arb.sv",
    DATA_DIR / "rdl_subreg_flop.sv",
    DATA_DIR / "rdl_subreg_ext.sv",
    DATA_DIR / "rdl_subreg.sv",
]

# Realistic 32-bit peripheral RDL covering external WO/RO, wire status, W1C,
# sw=rw/hw=na, non-zero resets, and a sparse offset gap (0x14 unmapped).
PERIPH32_RDL = """\
addrmap periph32 {
  default regwidth = 32;
  default accesswidth = 32;

  external reg {
    field { sw = w; hw = r; swmod; } data[7:0];
  } TXDATA @ 0x00;

  external reg {
    field { sw = r; hw = w; swacc; } data[7:0];
  } RXDATA @ 0x04;

  reg {
    field { sw = r; hw = w; } tx_full[0:0];
    field { sw = r; hw = w; } rx_valid[1:1];
    field { sw = rw; hw = w; onwrite = woclr; } rx_overrun[2:2] = 0;
    field { sw = rw; hw = w; onwrite = woclr; } framing_err[3:3] = 0;
  } STATUS @ 0x08;

  reg {
    field { sw = rw; hw = r; } div[15:0] = 868;
  } BAUDDIV @ 0x0C;

  reg {
    field { sw = rw; hw = r; swmod; } rx_en[0:0] = 0;
    field { sw = rw; hw = r; } tx_en[1:1] = 0;
  } IRQ_EN @ 0x10;

  // Intentional gap at 0x14 to test reg_err on unmapped offset.
  reg {
    field { sw = rw; hw = na; } val[31:0] = 0x12345678;
  } SCRATCH @ 0x18;

  reg {
    field { sw = rw; hw = rw; swmod; } count[7:0] = 0;
  } HW_WR_TEST @ 0x1C;
};
"""


def run_peakrdl_sv(
    rdl_path: Path,
    out_dir: Path,
    reset_polarity: str = "low",
    reset_type: str = "sync",
) -> tuple[Path, Path]:
    subprocess.run(
        [
            "peakrdl",
            "sv",
            "--reset-polarity",
            reset_polarity,
            "--reset-type",
            reset_type,
            "-o",
            str(out_dir),
            str(rdl_path),
        ],
        check=True,
    )
    pkgs = list(out_dir.glob("*_reg_pkg.sv"))
    tops = list(out_dir.glob("*_reg_top.sv"))
    assert len(pkgs) == 1 and len(tops) == 1
    return pkgs[0], tops[0]


@pytest.mark.parametrize(
    "polarity,rtype,expected",
    [
        ("high", "async", "ActiveHighAsync"),
        ("low", "async", "ActiveLowAsync"),
        ("high", "sync", "ActiveHighSync"),
        ("low", "sync", "ActiveLowSync"),
    ],
)
def test_reset_cli_options(tmp_path: Path, polarity: str, rtype: str, expected: str) -> None:
    rdl = tmp_path / "periph32.rdl"
    rdl.write_text(PERIPH32_RDL)
    _, reg_top = run_peakrdl_sv(rdl, tmp_path / "out", polarity, rtype)
    text = reg_top.read_text()
    assert f"parameter reset_type_e ResetType = {expected}," in text


def test_external_and_struct_generation(tmp_path: Path) -> None:
    rdl = tmp_path / "periph32.rdl"
    rdl.write_text(PERIPH32_RDL)
    reg_pkg, reg_top = run_peakrdl_sv(rdl, tmp_path / "out", "low", "sync")
    pkg_text = reg_pkg.read_text()
    top_text = reg_top.read_text()

    # External registers instantiate rdl_subreg_ext.
    assert "rdl_subreg_ext #(" in top_text
    assert "u_txdata_data" in top_text
    assert "u_rxdata_data" in top_text

    # reg_err is exposed and driven from addr_hit.
    assert "output logic          reg_err" in top_text
    assert "assign reg_err = (reg_we || reg_re) && !(|addr_hit);" in top_text

    # sw=rw; hw=na (SCRATCH) must not appear in reg2hw or hw2reg.
    assert "periph32_reg2hw_scratch_t" not in pkg_text
    assert "periph32_hw2reg_scratch_t" not in pkg_text

    # Plain case (no unique case) for X-prop discipline.
    assert "unique case" not in top_text


@pytest.mark.parametrize("case", ["periph32", "addrmap"])
def test_lint_slang_and_verilator(tmp_path: Path, case: str) -> None:
    if case == "periph32":
        rdl = tmp_path / "periph32.rdl"
        rdl.write_text(PERIPH32_RDL)
        top_mod = "periph32_reg_top"
    else:
        rdl = REGRESSION_RDL
        top_mod = "test_reg_top"

    reg_pkg, reg_top = run_peakrdl_sv(rdl, tmp_path / "out", "low", "sync")
    sources = [str(p) for p in [*SUBREG_FILES, reg_pkg, reg_top]]

    if shutil.which("slang"):
        subprocess.run(
            [
                "slang",
                "-Weverything",
                "-Werror",
                "-Wno-unused-def",
                "--waiver-file",
                str(SLANG_WAIVERS),
                "--top",
                top_mod,
                *sources,
            ],
            check=True,
        )

    if shutil.which("verilator"):
        subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-Wno-UNUSEDPARAM",
                str(VERILATOR_WAIVERS),
                "--top-module",
                top_mod,
                *sources,
            ],
            check=True,
        )


def test_periph32_cocotb_sim(tmp_path: Path) -> None:
    if not shutil.which("verilator"):
        pytest.skip("verilator not on PATH")

    rdl = tmp_path / "periph32.rdl"
    rdl.write_text(PERIPH32_RDL)
    reg_pkg, reg_top = run_peakrdl_sv(rdl, tmp_path / "out", "low", "sync")

    build = tmp_path / "build"
    runner = get_runner("verilator")
    runner.build(
        sources=[*SUBREG_FILES, reg_pkg, reg_top],
        hdl_toplevel="periph32_reg_top",
        build_args=[
            "-Wall",
            "-Wno-UNUSEDPARAM",
            "--x-assign",
            "unique",
            "--x-initial",
            "unique",
            str(VERILATOR_WAIVERS),
        ],
        build_dir=build,
        always=True,
    )
    runner.test(
        hdl_toplevel="periph32_reg_top",
        test_module="cocotb_reg_top",
        test_dir=build,
        plusargs=["+verilator+rand+reset+2", "+verilator+seed+1"],
        extra_env={"PYTHONPATH": str(Path(__file__).resolve().parent)},
    )

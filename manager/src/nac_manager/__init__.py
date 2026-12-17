"""NAC UART Manager - Manage a Peugeot/Citroën NAC head unit via UART serial console."""

__version__ = "0.1.0"

try:
    from _nac_release import RELEASE  # only in nac-manager.exe: tools/build_exe.py writes it
except ImportError:
    RELEASE = ""  # from the source, or installed with pip

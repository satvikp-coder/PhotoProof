#!/usr/bin/env python3
"""Build script for both PhotoProof products.
Usage:
    python build_products.py              # Build both products
    python build_products.py --desktop    # Build only Product 1 (Desktop GUI)
    python build_products.py --cli        # Build only Product 2 (CLI Scanner)
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

try:
    import PyInstaller  # type: ignore[import-untyped]
except ImportError:
    PyInstaller = None


ROOT = Path(__file__).resolve().parent


def run(cmd: list[str]) -> None:
    """Run a command and raise on failure."""
    print(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, check=False, cwd=ROOT)  # noqa: S603
    if result.returncode != 0:
        print(f"FAILED: {' '.join(cmd)}", file=sys.stderr)
        sys.exit(result.returncode)


def build_desktop() -> None:
    """Build Product 1: PhotoProof Forensic Desktop GUI."""
    print("\n" + "=" * 60)
    print("Building Product 1: PhotoProof Forensic Desktop")
    print("=" * 60)
    run(
        [
            "pyinstaller",
            "Product1_PhotoProofDesktop/PhotoProof_Desktop.spec",
            "--noconfirm",
        ]
    )
    print("\nProduct 1 built: dist/PhotoProof_Forensic_Desktop.exe")


def build_cli() -> None:
    """Build Product 2: PhotoProof CLI Scanner."""
    print("\n" + "=" * 60)
    print("Building Product 2: PhotoProof CLI Scanner")
    print("=" * 60)
    run(
        [
            "pyinstaller",
            "Product2_PhotoProofCLI/PhotoProof_CLI.spec",
            "--noconfirm",
        ]
    )
    print("\nProduct 2 built: dist/PhotoProof_CLI_Scanner.exe")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build PhotoProof products as EXE files")
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="Build only Product 1 (Desktop GUI)",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Build only Product 2 (CLI Scanner)",
    )
    args = parser.parse_args()

    # Check PyInstaller is available
    if PyInstaller is None:
        print("Installing PyInstaller...")
        run([sys.executable, "-m", "pip", "install", "pyinstaller"])

    if args.desktop:
        build_desktop()
    elif args.cli:
        build_cli()
    else:
        build_desktop()
        build_cli()

    print("\n" + "=" * 60)
    print("All products built successfully!")
    print("=" * 60)
    print("\nOutput files:")
    print("  Product 1: dist/PhotoProof_Forensic_Desktop.exe")
    print("  Product 2: dist/PhotoProof_CLI_Scanner.exe")


if __name__ == "__main__":
    main()

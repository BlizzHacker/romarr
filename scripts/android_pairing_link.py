#!/usr/bin/env python3
"""Print a ROMarr address-only Android pairing invitation."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from romarr.device_pairing import invitation  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("https_origin")
    args = parser.parse_args()
    try:
        print(invitation(args.https_origin))
    except ValueError:
        parser.error("Enter a shareable HTTPS server origin without credentials, path, query or fragment.")


if __name__ == "__main__":
    main()

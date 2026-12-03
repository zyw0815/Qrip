"""Developer-only first-stage WSL probe; never takes account credentials."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from apple_runtime_windows import ManagedWsl


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--state-directory", type=Path, required=True)
    args = parser.parse_args()
    runtime = ManagedWsl(args.state_directory)
    runtime.create(args.image, sha256=args.sha256)
    architecture = runtime.run("/bin/uname", "-m")
    if architecture != "x86_64":
        raise RuntimeError("unexpected_guest_architecture")
    print(json.dumps({"distro": runtime.name, "architecture": architecture,
        "kernel": runtime.run("/bin/uname", "-r"), "ownership_verified": True,
        "wrapper_verified": False}))


if __name__ == "__main__":
    main()

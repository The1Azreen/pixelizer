"""Download the AI background-removal model (U^2-Net-p, 4.6 MB) into ./models.

It runs through onnxruntime: on the CPU by default, or on the GPU if you install
onnxruntime-directml (Windows, any DX12 GPU) or onnxruntime-gpu (NVIDIA CUDA).

The download is checked against a pinned size and SHA-256 before it is installed, so
a truncated, corrupted or substituted file is never loaded.
"""

import hashlib
import sys
import urllib.request

from pixelize import CUTOUT_MODEL

URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx"
# rembg publishes md5 8e83ca70e441ab06c318d82300c84806 for this URL; the file with that md5 has:
SIZE = 4_574_861
SHA256 = "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8"
TIMEOUT = 30  # seconds without data before giving up


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def is_installed():
    """True if the model file is present and is exactly the expected file."""
    return (CUTOUT_MODEL.is_file() and CUTOUT_MODEL.stat().st_size == SIZE
            and _sha256(CUTOUT_MODEL) == SHA256)


def main(progress=None):
    """Download and verify the model. progress: optional callback(fraction) for the GUI.

    Raises RuntimeError (or OSError for network problems) if the download fails or doesn't verify;
    a partial file is never left behind.
    """
    if is_installed():
        print(f"AI model already installed: {CUTOUT_MODEL}")
        return
    if CUTOUT_MODEL.is_file():
        print("Installed AI model doesn't match the expected file; downloading it again.")
    print(f"Downloading {URL}")
    CUTOUT_MODEL.parent.mkdir(parents=True, exist_ok=True)
    part = CUTOUT_MODEL.with_suffix(".part")
    h, done = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(URL, timeout=TIMEOUT) as r, open(part, "wb") as f:
            while chunk := r.read(1 << 16):
                done += len(chunk)
                if done > SIZE:
                    raise RuntimeError("AI model download is larger than expected; stopped.")
                f.write(chunk)
                h.update(chunk)
                if progress:
                    progress(done / SIZE)
        if done != SIZE:
            raise RuntimeError(f"AI model download was cut short ({done:,} of {SIZE:,} bytes). Try again.")
        if h.hexdigest() != SHA256:
            raise RuntimeError("AI model download failed its checksum, so it was not installed.")
        part.replace(CUTOUT_MODEL)
    finally:
        part.unlink(missing_ok=True)
    print(f"Installed AI model to {CUTOUT_MODEL}")
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        print("Note: also run `pip install onnxruntime` (or onnxruntime-directml for GPU).", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as e:
        sys.exit(f"Error: {e}")

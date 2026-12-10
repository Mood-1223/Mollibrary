"""Install the optional ONNX encoder for reference-assisted EPUB alignment."""
import argparse
from pathlib import Path

from .fetch import ensure_file
from .store import cache_dir

_REPO = "Xenova/multilingual-e5-small"
_REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
_FILES = (
    ("onnx/model_quantized.onnx", "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193", 118308185),
    ("tokenizer.json", "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39", 17082730),
)


_LABSE = (
    ("Xenova/LaBSE", "147002d501fc76ecd313c631999ea796520fea74",
     "onnx/model_quantized.onnx", "2d209704455c8e5718dbef9c46ca22c823eb35256b74b4122d90845310c7ef82", 471527949),
    ("Xenova/LaBSE", "147002d501fc76ecd313c631999ea796520fea74",
     "tokenizer.json", "09216b42d2697b7b4a26ac05ff09ba8bf52dc19b896c5ceee8bbff9f39055322", 13631919),
    ("sentence-transformers/LaBSE", "836121a0533e5664b21c7aacc5d22951f2b8b25b",
     "2_Dense/model.safetensors", "f866c945fa2147ce4940c8ead0b4b20af4217e0f4664bd35f41c2a0967c4fe77", 2362528),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("e5", "labse"), default="e5")
    model = parser.parse_args().model
    root = Path(__file__).resolve().parents[2]
    dest = cache_dir(root) / "merge-alignment"
    if model == "labse":
        dest /= "labse"
    dest.mkdir(parents=True, exist_ok=True)
    files = _LABSE if model == "labse" else [(_REPO, _REVISION, *entry) for entry in _FILES]
    for repo, revision, path, sha, size in files:
        urls = [
            f"https://hf-mirror.com/{repo}/resolve/{revision}/{path}?download=true",
            f"https://huggingface.co/{repo}/resolve/{revision}/{path}",
        ]
        if model == "e5":
            urls.insert(0, f"https://modelscope.cn/models/{repo}/resolve/master/{path}")
        ensure_file(urls, dest / Path(path).name, sha, size, f"EPUB reference alignment ({model})")
    print(dest)


if __name__ == "__main__":
    main()

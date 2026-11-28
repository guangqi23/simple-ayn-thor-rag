from functools import lru_cache

from fastembed import TextEmbedding

# fastembed runs the model on ONNX Runtime, which needs far less memory than PyTorch.
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
FIELDS = [
    ("Game", "game"),
    ("System", "system"),
    ("Device", "device"),
    ("Emulator", "emulator"),
    ("Performance", "performance"),
]
#  things to specifically include in the embeddings
KEY_SETTINGS = {"emulator_version", "wine_version", "graphics_driver"}


def report_to_text(report):
    """Turn one report into labelled lines, leaving out empty fields."""
    lines = [f"{label}: {report[key]}" for label, key in FIELDS if report.get(key)]
    lines += [
        f"{s['label']}: {s['displayValue']}"
        for s in report.get("settings") or []
        if s["name"] in KEY_SETTINGS and s["displayValue"]
    ]
    # Notes go last, so a long note is what gets cut off, not the settings.
    if report.get("notes"):
        lines.append(f"Notes: {report['notes']}")
    return "\n".join(lines)


@lru_cache(maxsize=1)
def get_model():
    return TextEmbedding(MODEL_NAME)


def embed(texts):
    """Return one length-1 vector per text (the model cuts off after 256 tokens)."""
    return list(get_model().embed(texts, batch_size=16))

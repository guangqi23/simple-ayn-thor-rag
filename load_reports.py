import json
from pathlib import Path

# Written by: node fetch-reports.mjs --details
DATA_FILE = Path(__file__).parent / "data" / "ayn-thor-reports.json"


def load_chunks(path=DATA_FILE):
    """Load the dataset and return one chunk per report."""
    with path.open(encoding="utf-8") as f:
        reports = json.load(f)
    return [{"source": path.name, "report": report} for report in reports]


if __name__ == "__main__":
    print(f"len(chunks) = {len(load_chunks())}")

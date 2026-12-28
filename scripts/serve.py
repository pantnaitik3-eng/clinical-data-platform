import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn

from clinical.api import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the clinical count-only API.")
    parser.add_argument("--out", default=Path("out"), type=Path)
    args = parser.parse_args()

    database_path = args.out / "safe.duckdb"
    app = create_app(str(database_path))
    uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()

"""Remove hyperlink markup from Feishu Base text cells, retaining displayed text."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from feishu_base import normalize_table_text

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-token", required=True)
    parser.add_argument("--table-id", required=True)
    args = parser.parse_args()
    print(json.dumps(normalize_table_text(args.base_token, args.table_id)))

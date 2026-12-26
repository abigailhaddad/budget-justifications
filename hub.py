"""Move the metadata and new files to and from the Hugging Face dataset. Needs HF_TOKEN.

pull: fetch only the CSVs, so the collector knows what it already has.
push: upload the CSVs and whatever files this run downloaded.
"""
import shutil
import sys
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

direction, repo, folder = sys.argv[1], sys.argv[2], Path(sys.argv[3])
if direction == "pull":
    snapshot_download(repo, repo_type="dataset", local_dir=folder, allow_patterns=["*.csv"])
elif direction == "push":
    shutil.copy(Path(__file__).with_name("card.md"), folder / "README.md")
    HfApi().upload_folder(repo_id=repo, repo_type="dataset", folder_path=folder, ignore_patterns=["docs/*/partial"])
else:
    sys.exit("usage: hub.py pull|push REPO FOLDER")

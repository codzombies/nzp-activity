import os
from pathlib import Path


def cog_data_path(cog=None):
    path = Path(os.environ["NZP_HARNESS_DATA"])
    path.mkdir(parents=True, exist_ok=True)
    return path

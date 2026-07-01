import os

import nltk

from common.file_utils import get_project_base_directory


def configure_nltk_data_path() -> str | None:
    local_nltk_data = os.path.join(get_project_base_directory(), "nltk_data")
    if not os.path.isdir(local_nltk_data):
        return None

    os.environ.setdefault("NLTK_DATA", local_nltk_data)
    if local_nltk_data not in nltk.data.path:
        nltk.data.path.insert(0, local_nltk_data)

    return local_nltk_data

#
#  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#

"""Centralized document-store naming.

The production Elasticsearch service account is restricted to ``yyzd_es*``.
Keep the legacy ``ragflow`` prefix for non-Elasticsearch engines, whose table
names are not governed by that Elasticsearch permission boundary.
"""

import os
import re


DEFAULT_ES_INDEX_PREFIX = "yyzd_es"
LEGACY_NON_ES_PREFIX = "ragflow"
_VALID_PREFIX = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _doc_engine() -> str:
    return os.getenv("DOC_ENGINE", "elasticsearch").strip().lower()


def es_index_prefix() -> str:
    """Return and validate the Elasticsearch namespace prefix.

    A trailing ``*`` is accepted in operator input because the cloud service
    describes the permission as ``yyzd_es*``; concrete index names never keep
    that wildcard.  The namespace is deliberately constrained to start with
    ``yyzd_es`` so a configuration typo cannot create indices outside the
    granted production scope.
    """

    value = os.getenv("ES_INDEX_PREFIX", DEFAULT_ES_INDEX_PREFIX).strip().lower()
    value = value.rstrip("*").rstrip("_")
    if not value or not _VALID_PREFIX.fullmatch(value):
        raise ValueError(f"Invalid ES_INDEX_PREFIX: {value!r}")
    if not value.startswith(DEFAULT_ES_INDEX_PREFIX):
        raise ValueError(
            f"ES_INDEX_PREFIX must stay inside the {DEFAULT_ES_INDEX_PREFIX}* namespace"
        )
    return value


def document_store_prefix() -> str:
    if _doc_engine() == "elasticsearch":
        return es_index_prefix()
    return LEGACY_NON_ES_PREFIX


def chunk_index_name(tenant_id: str) -> str:
    if not tenant_id:
        raise ValueError("tenant_id is required for a chunk index")
    return f"{document_store_prefix()}_{tenant_id}"


def doc_meta_index_name(tenant_id: str) -> str:
    if not tenant_id:
        raise ValueError("tenant_id is required for a metadata index")
    return f"{document_store_prefix()}_doc_meta_{tenant_id}"


def chunk_index_pattern() -> str:
    return f"{es_index_prefix()}_*"


def doc_meta_index_pattern() -> str:
    return f"{es_index_prefix()}_doc_meta_*"


def assert_es_index_name(index_name: str) -> str:
    """Reject concrete Elasticsearch index names outside ``yyzd_es*``."""

    prefix = es_index_prefix()
    if index_name != prefix and not index_name.startswith(f"{prefix}_"):
        raise ValueError(
            f"Elasticsearch index {index_name!r} is outside the required {prefix}* namespace"
        )
    return index_name

//
//  Copyright 2026 The InfiniFlow Authors. All Rights Reserved.
//
//  Licensed under the Apache License, Version 2.0 (the "License");
//  you may not use this file except in compliance with the License.
//  You may obtain a copy of the License at
//
//      http://www.apache.org/licenses/LICENSE-2.0
//
//  Unless required by applicable law or agreed to in writing, software
//  distributed under the License is distributed on an "AS IS" BASIS,
//  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
//  See the License for the specific language governing permissions and
//  limitations under the License.
//

package utility

import (
	"fmt"
	"os"
	"regexp"
	"strings"
)

const (
	DefaultElasticsearchIndexPrefix = "yyzd_es"
	legacyNonElasticsearchPrefix    = "ragflow"
)

var validElasticsearchIndexPrefix = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]*$`)

// ElasticsearchIndexPrefix returns the cloud-authorized ES namespace.
// Invalid values panic during service initialization instead of allowing the
// process to create data outside yyzd_es*.
func ElasticsearchIndexPrefix() string {
	prefix := strings.ToLower(strings.TrimSpace(os.Getenv("ES_INDEX_PREFIX")))
	if prefix == "" {
		prefix = DefaultElasticsearchIndexPrefix
	}
	prefix = strings.TrimSuffix(prefix, "*")
	prefix = strings.TrimSuffix(prefix, "_")
	if prefix == "" || !validElasticsearchIndexPrefix.MatchString(prefix) {
		panic(fmt.Sprintf("invalid ES_INDEX_PREFIX %q", prefix))
	}
	if !strings.HasPrefix(prefix, DefaultElasticsearchIndexPrefix) {
		panic(fmt.Sprintf("ES_INDEX_PREFIX must stay inside %s*", DefaultElasticsearchIndexPrefix))
	}
	return prefix
}

func documentStorePrefix() string {
	engine := strings.ToLower(strings.TrimSpace(os.Getenv("DOC_ENGINE")))
	if engine == "" || engine == "elasticsearch" {
		return ElasticsearchIndexPrefix()
	}
	return legacyNonElasticsearchPrefix
}

// ChunkIndexName returns the per-tenant document chunk index/table name.
func ChunkIndexName(tenantID string) string {
	return fmt.Sprintf("%s_%s", documentStorePrefix(), tenantID)
}

// DocMetaIndexName returns the per-tenant document metadata index/table name.
func DocMetaIndexName(tenantID string) string {
	return fmt.Sprintf("%s_doc_meta_%s", documentStorePrefix(), tenantID)
}

func ElasticsearchChunkIndexPattern() string {
	return ElasticsearchIndexPrefix() + "_*"
}

func ElasticsearchDocMetaIndexPattern() string {
	return ElasticsearchIndexPrefix() + "_doc_meta_*"
}

# Knowledge Base Optimization Design

Date: 2026-06-30

## Goal

Optimize RAGFlow knowledge bases for public-security business use by adding fixed business categories, mandatory RuoYi department ownership for new knowledge bases and documents, ACL-based sharing, and unified visibility queries across owner, team, role, department, and explicit share scopes.

## Current Context

The active codebase is `ragflow-main`. The workspace already contains in-progress changes for knowledge-base categories and ACL sharing:

- `knowledgebase.category`
- `knowledgebase_acl`
- `KnowledgebaseAclService`
- category and ACL endpoints under `/api/v1/datasets`
- frontend category selector and share panel

This design continues that direction and fills the remaining department-ownership and consistency gaps instead of replacing the existing approach.

## Categories

Knowledge bases support exactly these business categories:

| Value | Label |
| --- | --- |
| `command_decision` | 指挥决策类 |
| `criminal_investigation` | 刑事侦查类 |
| `basic_control` | 基础管控类 |
| `law_supervision` | 执法监督类 |
| `public_service` | 民生服务类 |
| `traffic_management` | 交通管理类 |
| `general` | 通识类 |

The category value is stored on `knowledgebase.category`. Labels are loaded in this order:

1. Redis key `sys_dict:ragflow_kb_category`
2. RuoYi dictionary API

If neither source has data, the category list is empty; category definitions must be maintained in RuoYi dictionary data.

The frontend keeps a category selector in create and settings forms. Category is optional for historical compatibility, but new business usage should choose one of the seven supported values.

## Department Ownership

New knowledge bases and new documents must store the current login user's RuoYi department.

Add department fields to:

- `knowledgebase.department_id`
- `knowledgebase.department_name`
- `document.department_id`
- `document.department_name`

`department_id` is required for new writes and comes from the authenticated user's synchronized RuoYi profile, primarily `user.org_code`. `department_name` is copied from synchronized RuoYi department data when available. The frontend does not submit department fields and does not show a department selector.

Write behavior:

- `POST /api/v1/datasets` rejects the request when the current user has no `org_code`.
- `POST /api/v1/datasets/{dataset_id}/documents` rejects local uploads, empty documents, and web documents when the current user has no `org_code`.
- Error message should be explicit: `当前用户未绑定 RuoYi 部门，不能创建知识库/上传文档，请联系管理员同步部门信息。`

Historical compatibility:

- Existing knowledge bases and documents may have empty department fields after migration.
- Read paths must tolerate empty department fields.
- Historical backfill is out of scope for this feature and can be handled by a separate backfill script.

## Sharing Model

Sharing is ACL-based visibility, not public-link sharing.

The `knowledgebase_acl` table stores rows for:

- `target_type=user`: RuoYi `userId`, with compatibility for local RAGFlow user ID
- `target_type=role`: RuoYi `roleKey`
- `target_type=dept`: RuoYi `deptId`

Department ACL supports:

- `include_children=false`: only users whose current department equals `target_id`
- `include_children=true`: users whose current department is `target_id` or whose ancestor department list contains `target_id`

Only `viewer` access is supported in this phase.

Owner permissions:

- owner can view and manage ACL rows
- owner can update, delete, upload, parse, stop parsing, update metadata, modify tags, and manage knowledge-base settings

ACL viewer permissions:

- can see the knowledge base in list and detail views
- can read documents, chunks, graph, metadata, labels, and parse logs
- can use the knowledge base in chat/retrieval
- cannot upload, create, delete, parse, stop parsing, update settings, update metadata, manage tags, or change ACL

## Visibility Queries

Knowledge-base visibility is centralized in `KnowledgebaseService._visibility_and_status_filter()`.

A knowledge base is visible when:

- its status is valid, and
- the current user is the owner, or
- the existing `team` permission logic grants access, or
- `knowledgebase_acl` grants viewer access through user, role, or department matching

List responses include:

- `category`
- `category_label`
- `department_id`
- `department_name`
- `is_owner`
- `readonly`

`readonly` is `true` when the current user can see the knowledge base but is not the owner. Write APIs must still enforce owner checks server-side.

The implementation adds list filters for these dimensions:

- category
- owner
- department ownership fields: `department_id` or `ext.department_id`
- ACL target scope: `acl_target_type` plus `acl_target_id`, or `ext.acl_target_type` plus `ext.acl_target_id`

ACL target scope filters return knowledge bases shared to a specific user, role, or department target. These filters are still combined with the current user's visibility filter, so a user cannot discover knowledge bases outside their own visible range.

## API Design

### Categories

`GET /api/v1/datasets/categories`

Returns category options with at least:

- `label`
- `value`
- `sort`

### Create Knowledge Base

`POST /api/v1/datasets`

Request keeps the existing shape and supports:

- `name`
- `embedding_model`
- `chunk_method`
- `pipeline_id`
- `category`

Server adds:

- `department_id`
- `department_name`

If `current_user.org_code` is empty, return an argument/data error with the RuoYi department binding message.

### Update Knowledge Base

`PUT /api/v1/datasets/{dataset_id}`

Supports updating category and existing settings. Department fields are not client-editable in this phase.

### List Knowledge Bases

`GET /api/v1/datasets`

Supports current list filters plus:

- `department_id`
- `ext.department_id`
- `acl_target_type`
- `acl_target_id`
- `ext.acl_target_type`
- `ext.acl_target_id`

The endpoint returns department and readonly metadata for each row.

### Share Options

`GET /api/v1/datasets/share/options?type=user|role|dept&keyword=...`

Proxies RuoYi user, role, and department directory lookup using the current RuoYi token.

### ACL Read

`GET /api/v1/datasets/{dataset_id}/acl`

Owner only.

### ACL Replace

`PUT /api/v1/datasets/{dataset_id}/acl`

Owner only. Request:

```json
{
  "items": [
    {
      "target_type": "dept",
      "target_id": "320100",
      "target_name": "南京市公安局",
      "include_children": true,
      "access_level": "viewer"
    }
  ]
}
```

### Document Create and Upload

`POST /api/v1/datasets/{dataset_id}/documents`

The endpoint handles local, empty, and web document creation. All three paths must call a shared department resolver and reject missing `org_code`.

Server adds:

- `department_id`
- `department_name`

### Document List

`GET /api/v1/datasets/{dataset_id}/documents`

Returns department fields for documents. Read access follows knowledge-base accessibility rules.

## Data Flow

Create knowledge base:

1. Auth middleware resolves current RAGFlow user.
2. Backend validates current user has synchronized RuoYi department data.
3. Backend builds knowledge-base payload with category and department fields.
4. Knowledge base is saved.
5. Response includes category, department, owner, and readonly fields.

Upload document:

1. Auth middleware resolves current RAGFlow user.
2. Backend validates current user has synchronized RuoYi department data.
3. Backend validates dataset ownership for write operations.
4. Backend builds each document payload with department fields.
5. Documents are saved and returned with department fields.

List visible knowledge bases:

1. Backend gets current user's joined tenants and RuoYi subject data.
2. Query combines owner, team, and ACL visibility filters.
3. Response decorates each row with label, department, `is_owner`, and `readonly`.

## Error Handling

Missing department:

- Block new knowledge-base creation.
- Block document upload, empty document creation, and web document creation.
- Do not block reads of historical data with empty department fields.

RuoYi directory failures:

- Category lookup falls back to local category constants.
- Share option lookup returns a clear error because user, role, and department candidates cannot be trusted without RuoYi data.

Invalid ACL:

- Reject unsupported `target_type`.
- Reject empty `target_id`.
- Reject any `access_level` other than `viewer`.

Write access:

- ACL viewer attempts on write endpoints return authorization errors.
- Owner checks remain the source of truth for write operations.

## Testing Plan

Backend unit tests:

- ACL subject builds from `user.id`, `user.ruoyi_user_id`, `user.ruoyi_roles`, `user.org_code`, and `user.ruoyi_dept_ancestors`.
- ACL matching works for user, role, department exact, and department include-children.
- Private knowledge base is visible to an ACL viewer.
- ACL viewer cannot write.
- Knowledge-base creation rejects users without `org_code`.
- Knowledge-base creation writes `department_id` from `org_code`.
- Local upload writes document department fields.
- Empty document creation writes document department fields.
- Web document creation writes document department fields.
- Upload/create document rejects users without `org_code`.

Frontend checks:

- Create dialog submits category but no department field.
- Upload dialog submits files/parser config but no department field.
- Settings share panel can add user, role, and department entries.
- Readonly knowledge bases hide or disable write actions.

Verification commands:

```bash
uv run --group test python -m compileall api/db/db_models.py api/db/services/knowledgebase_acl_service.py api/db/services/knowledgebase_service.py api/apps/services/dataset_api_service.py api/apps/restful_apis/dataset_api.py api/apps/restful_apis/document_api.py api/db/services/file_service.py
uv run --group test python -m pytest test/unit_test/api/db/services/test_knowledgebase_acl_service.py test/unit_test/api/db/services/test_dataset_access_permissions.py -q
cd web && npm run lint
```

## Out of Scope

- Public share links.
- Editor/admin ACL levels.
- Historical department backfill.
- A new global RBAC subsystem.
- Client-side department selection.

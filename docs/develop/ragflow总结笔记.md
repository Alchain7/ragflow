# RAGFlow 安装部署调试开发记录

## 为什么引入 RAGFlow

问题：有了 AI，为什么还要引入 RAGFlow，是不是多此一举？

答：不是。普通大模型回答问题时，主要依赖它训练时学到的通用知识，容易出现以下问题：

- 不知道企业内部资料。
- 不知道最新文档。
- 容易编答案。
- 无法引用来源。

例如询问“我们公司的报销流程是什么”，这是企业内部流程，普通大模型通常并不清楚，甚至可能会乱回答。

RAG 的处理方式：

1. 从公司制度文档里找到“报销流程”相关片段。
2. 把这些片段发给大模型。
3. 大模型根据公司文档生成回答。
4. 最好还能附上引用来源，方便核对答案依据。

RAGFlow 是一个用来做 RAG 的平台，可以集中管理文档和零散信息，建立知识库，生成模型使用的向量，完成检索，并调用大模型生成回复。

因此，RAGFlow 更适合企业内部知识问答、内部资料检索和带来源依据的智能问答场景。

## 开发人员需要做什么

开发人员在 RAGFlow 项目中的主要工作：

1. 使用 RAGFlow 的基本功能，将基础能力整理并提供给用户使用。
2. 提高问题命中率，通过知识库配置、检索参数、切片策略、提示词等方式进行调优。
3. 提高资料和知识图谱的整合程度，让系统能够更精准地归纳信息并回答问题。

PS：第 2、3 条本质上应该看作同一个问题，都是围绕“如何让系统稳定命中正确资料并生成准确回答”展开。需要考虑的手段包括：`PageIndex`、关键词、`rerank`、`auto-question`、`auto-keyword`、`RAPTOR`、知识图谱、`PageRank`。

针对这些手段，需要先判断文档类型，再选择合适的工具：

| 文档类型或场景 | 优先考虑的手段 | 说明 |
| --- | --- | --- |
| 内部制度、手册、规范 | `PageIndex`、关键词、`rerank` | `PageIndex` 用来提取目录、章节等结构信息，避免切片后上下文丢失；关键词用来补充制度名、业务术语、简称等精确匹配信息；`rerank` 用来对已召回的切片重新排序，把最相关的内容排到前面。 |
| FAQ、客服问答、产品说明 | `auto-question`、`auto-keyword` | `auto-question` 会根据每个切片自动生成可能被用户问到的问题；`auto-keyword` 会自动生成关键词、同义词或业务词，提升不同问法下的命中率。 |
| 长篇复杂文档、多章节推理 | `RAPTOR` | `RAPTOR` 会把文档切片按语义相似度分组，再逐层总结成树状结构，既保留底层细节，也形成上层摘要，适合跨章节、多步骤推理类问题。 |
| 角色、流程、组织、系统关系复杂 | 知识图谱 | 知识图谱会抽取实体和关系，例如人员、部门、流程、系统、制度之间的关联，适合回答“谁负责”“流程经过哪些节点”“A 和 B 有什么关系”这类关系型问题。 |
| 多个知识库同时检索，并且有新旧、权威等级 | `PageRank` | `PageRank` 用来给知识库设置优先级，让新版本、权威资料或指定知识库中的切片在排序时更靠前，避免旧资料或低权威资料干扰答案。 |

## v0.26 代码管理方式

RAGFlow v0.26 版本代码管理需要维护 3 个分支：

官方 GitHub 仓库地址：https://github.com/infiniflow/ragflow

| 分支 | 用途 |
| --- | --- |
| `master` | 拉取官方最新代码。 |
| `gitee_zq` | 保持定制开发代码。 |
| `gitee_merged` | 用于合并测试。 |

推荐流程：

1. `master` 分支保持同步官方最新代码。
2. `gitee_zq` 分支用于日常定制开发。
3. 将官方更新与定制开发内容合并到 `gitee_merged` 分支进行测试。
4. 测试没有问题后，再决定是否将 `gitee_merged` 合回 `gitee_zq`，或直接用于部署。

## RAGFlow 工程化改造：引入 RuoYi 基础能力

RAGFlow 本身更偏向 AI、RAG、知识库、文档解析、检索和问答能力，但在企业内部落地时，还需要一套成熟的后台基础能力，例如统一登录、用户管理、部门组织、字典配置、权限控制等。

因此，工程化改造的思路是：保留 RAGFlow 的 AI 和 RAG 核心能力，引入 RuoYi（若依）的企业后台基础能力，让 RAGFlow 更适合企业内部系统集成和长期维护。

主要引入内容：

| 能力 | 作用 |
| --- | --- |
| RuoYi 登录 | 统一登录入口，避免 RAGFlow 单独维护一套账号登录体系。 |
| 用户管理 | 使用企业内部用户体系，方便人员新增、停用、信息同步和账号管理。 |
| 部门管理 | 将用户和组织架构关联起来，为知识库、权限、数据范围控制提供基础。 |
| 字典管理 | 将系统中的枚举、类型、状态等配置化，减少硬编码，方便后台维护。 |
| 权限管理 | 按角色、菜单、接口、数据范围控制访问权限，满足企业内部安全要求。 |

改造思路：

1. 账号体系以 RuoYi 为主，RAGFlow 侧只保留与 AI、知识库、会话相关的用户映射关系。
2. 登录认证优先复用 RuoYi 登录态或令牌，减少多套登录带来的使用和维护成本。
3. 用户、部门、角色等基础数据由 RuoYi 统一管理，RAGFlow 根据业务需要同步或引用。
4. RAGFlow 中的知识库、文件、聊天助手、模型配置等资源，逐步接入用户、部门、角色权限。
5. 字典类配置优先放到 RuoYi 字典中维护，避免把业务状态写死在代码里。

这样做的好处：

- 统一账号入口，用户不需要在 RAGFlow 和企业系统之间重复登录。
- 复用成熟的用户、部门、角色、权限能力，减少重复造后台管理功能。
- 更容易接入企业已有组织架构和权限体系。
- 为知识库共享、部门可见、角色授权、数据隔离等功能打基础。
- 降低后续维护成本，业务配置可以通过后台维护，而不是频繁改代码。
- 提高系统安全性和可控性，适合企业内部正式部署。

一句话总结：RuoYi 负责企业后台基础能力，RAGFlow 负责 AI 知识库和 RAG 问答能力，两者结合后，系统更适合企业内部工程化落地。

## 集成 RuoYi 登录接口后的 RAGFlow 登录逻辑

集成 RuoYi 登录后，RAGFlow 的登录逻辑从“自己校验本地用户密码”改成了“把账号密码交给 RuoYi 校验，RAGFlow 只维护本地影子用户和业务数据”。

新的登录链路：

1. 前端调用 RAGFlow 登录接口。
2. RAGFlow 后端解密前端传入的密码。
3. RAGFlow 调用 RuoYi `/auth/login` 接口。
4. RuoYi 校验账号密码并返回 `access_token`。
5. RAGFlow 使用 RuoYi token 调用 `/system/user/getInfo` 获取当前用户信息。
6. RAGFlow 将 RuoYi 用户同步成本地影子用户。
7. RAGFlow 将本地登录凭证写入响应体 `access_token` 和响应头 `Authorization`，后续业务请求使用 RAGFlow 本地认证值访问 RAGFlow。
8. RuoYi 原始 token 作为 `ruoyi_access_token` 返回，主要用于需要继续联动 RuoYi 的场景，不作为普通 RAGFlow 业务接口的主认证值。

核心思路：

- RuoYi 负责身份认证，判断用户能不能登录。
- RAGFlow 不再直接判断 RuoYi 用户密码是否正确。
- RAGFlow 仍保留本地用户 ID，用来关联知识库、文件、会话、租户、模型配置等原有业务数据。
- RuoYi 用户和 RAGFlow 本地用户之间通过 `ruoyi_user_id`、`id_card` 等字段建立映射。

主要改动：

| 改动点 | 说明 |
| --- | --- |
| 新增认证开关 | 通过 `AUTH_PROVIDER` 或 `authentication.provider` 控制认证模式。当值为 `ruoyi` 时启用 RuoYi 登录。 |
| 改造登录接口 | `/api/v1/auth/login` 在 RuoYi 模式下不再走本地密码校验，而是调用 RuoYi 登录接口。 |
| 改造 token 来源 | 登录成功后 RAGFlow 返回本地 `access_token`，并放入响应头 `Authorization`；RuoYi 原始 token 放在 `ruoyi_access_token`。 |
| 改造当前用户识别 | RuoYi 登录只负责认证和用户信息同步；普通 RAGFlow 业务接口继续用本地认证值解析 `current_user`。 |
| 关闭本地 session fallback | RuoYi 模式下不再允许没有 `Authorization` 请求头时回退到本地 session，避免绕过统一身份认证。 |
| 新增用户同步逻辑 | RuoYi 用户登录后，同步或创建 RAGFlow 本地影子用户，保证知识库、文件等业务数据仍挂在本地用户 ID 下。 |
| 改造登出接口 | `/api/v1/auth/logout` 在 RuoYi 模式下会调用 RuoYi 登出接口，再失效 RAGFlow 本地 `access_token`。 |

用户同步规则：

1. 先按 `ruoyi_user_id` 查找 RAGFlow 本地用户。
2. 再按 `id_card` 查找旧的 RAGFlow 本地用户。
3. 如果两个条件命中的是同一个用户，则更新该用户的 RuoYi 信息。
4. 如果两个条件命中不同用户，则返回身份冲突错误。
5. 如果没有命中任何用户，则创建 RAGFlow 影子用户、默认租户和根目录。

这样设计的目的，是兼容原来已经通过 `idCard` 创建过的 RAGFlow 用户，避免接入 RuoYi 后重新创建用户，导致历史知识库、文件、API Token、聊天记录等数据断链。

新增或复用的用户字段：

| 字段 | 说明 |
| --- | --- |
| `id_card` | 对应 RuoYi `sys_user.user_name`，作为登录唯一标识。 |
| `ruoyi_user_id` | 对应 RuoYi `sys_user.user_id`，用于绑定 RuoYi 用户。 |
| `ruoyi_roles` | RuoYi 角色 key 列表。 |
| `ruoyi_permissions` | RuoYi 权限码列表，主要用于后续权限判断。 |
| `ruoyi_dept_ancestors` | RuoYi 部门祖先 ID 列表，主要用于部门树和数据范围判断。 |
| `org_code` | 当前部门 ID。 |
| `jh` | 警号。 |
| `phone` | 手机号。 |

受影响接口：

| 接口 | 影响 |
| --- | --- |
| `POST /api/v1/auth/login` | 直接受影响。RuoYi 模式下调用 RuoYi 登录，但返回给前端的主业务认证值是 RAGFlow 本地 `access_token`，RuoYi token 放在 `ruoyi_access_token`。 |
| `POST /api/v1/auth/logout` | 直接受影响。RuoYi 模式下调用 RuoYi 登出，再失效 RAGFlow 本地 token。 |
| `GET /api/v1/users/me` | 当前用户来自 RAGFlow 本地影子用户，返回中包含 `ruoyiUserId`、`ruoyiRoles` 等信息。 |
| `PATCH /api/v1/users/me` | 鉴权方式受影响，修改的仍是 RAGFlow 本地用户资料。RuoYi 模式下建议前端不要开放本地改密入口。 |
| 所有 `@login_required` 接口 | 间接受影响。`current_user` 使用 RAGFlow 本地认证值定位，同时保留 RuoYi 用户快照字段供权限判断。 |
| `GET /api/v1/datasets/categories` | 间接受影响。分类来源仍可来自 RuoYi 字典，但接口本身使用 RAGFlow 登录态鉴权。 |
| `GET /api/v1/datasets/share/options` | 间接受影响。分享候选来自 RuoYi 用户、角色、部门目录，但接口本身使用 RAGFlow 登录态鉴权。 |

主要涉及文件：

- `api/apps/restful_apis/user_api.py`
- `api/apps/services/ruoyi_auth_service.py`
- `api/apps/services/ruoyi_user_sync_service.py`
- `api/apps/__init__.py`
- `api/db/db_models.py`
- `common/settings.py`
- `conf/service_conf.yaml`

一句话总结：接入 RuoYi 后，RAGFlow 不再负责“判断这个人能不能登录”，而是让 RuoYi 负责身份认证；RAGFlow 负责把 RuoYi 用户映射成本地影子用户，并继续承载知识库、文件、会话、模型配置等 AI 业务数据。

## v0.26 本地后端调试启动方式

当前开发环境采用这种方式：Docker 跑基础依赖，本地跑 RAGFlow 后端，并且 API Server 可以通过 VS Code Debug。

- 基础依赖：`redis`、`es01`、`mysql`、`minio` 使用 Docker Compose 启动。
- 启动命令：`docker compose -f docker/docker-compose-base.yml up -d mysql es01 redis minio`
- 查看状态：`docker compose -f docker/docker-compose-base.yml ps`
- 后端服务：API Server 和 Task Server 使用 VS Code 启动。

目标：依赖服务继续使用 Docker 启动，RAGFlow 后端代码在本机 Python 环境中运行。这样修改后端代码后，不需要重新打镜像、删除容器、重建容器，可以直接重启本地进程或使用 VS Code 断点调试。

### 一、整体启动方式

最终采用的方式：

| 服务 | 启动方式 | 说明 |
| --- | --- | --- |
| MySQL | Docker Compose | 后端依赖服务。 |
| Valkey / Redis | Docker Compose | 后端缓存、队列相关依赖。 |
| Elasticsearch | Docker Compose | 文档索引和检索依赖。 |
| MinIO | Docker Compose | 文件对象存储依赖。 |
| API Server | VS Code Debug | 负责接收前端和外部接口请求，可以打断点。 |
| Task Executor | VS Code Task / 终端 | 负责文档解析、切片、向量化、异步任务处理。 |

简单理解：

- `API Server` 负责接收请求，例如登录、创建知识库、上传文件、聊天接口、查询任务状态等。
- `Task Executor` 负责后台任务，例如文档解析、OCR、chunk 切分、embedding、写入 ES / MinIO / MySQL 等。

### 二、Docker 只启动依赖服务

进入项目根目录：

```powershell
cd D:\code\workspace\ragflow\ragflow-github\ragflow-main
```

启动依赖服务：

```powershell
docker compose -f docker/docker-compose-base.yml up -d mysql es01 redis minio
```

查看状态：

```powershell
docker compose -f docker/docker-compose-base.yml ps
```

正常情况下应该看到 MySQL、Redis、MinIO、Elasticsearch 都是 `healthy`。

停止依赖服务：

```powershell
docker compose -f docker/docker-compose-base.yml stop mysql es01 redis minio
```

注意：本地调试后端时，不要启动完整的 `ragflow-cpu` 后端容器，否则容易占用本地后端端口 `9380`。

### 三、端口配置

为了避免本地后端和 Docker 容器端口冲突，`docker/.env` 中使用以下端口：

```text
EXPOSE_MYSQL_PORT=5455
REDIS_PORT=6381
SVR_WEB_HTTP_PORT=18087
SVR_WEB_HTTPS_PORT=8443
ES_PORT=1200
MINIO_PORT=9000
SVR_HTTP_PORT=9380
```

本地后端配置文件 `conf/service_conf.yaml` 需要连接这些 Docker 依赖端口：

```yaml
mysql:
  port: 5455

redis:
  host: 'localhost:6381'

es:
  hosts: 'http://localhost:1200'

minio:
  host: 'localhost:9000'
```

### 四、Python 环境准备

RAGFlow v0.26 本地使用 `uv` 管理 Python 虚拟环境和依赖。

在项目根目录执行：

```powershell
cd D:\code\workspace\ragflow\ragflow-github\ragflow-main
$env:CL="/utf-8"
$env:UV_LINK_MODE="copy"
uv sync --python 3.13 --frozen
uv run python download_deps.py
```

说明：

- `$env:CL="/utf-8"` 用来解决 Windows 上部分 C/C++ 扩展编译时的编码问题，例如 `editdistance`。
- `$env:UV_LINK_MODE="copy"` 用来避免 Windows 环境下硬链接、缓存链接导致的权限或文件占用问题。
- `uv sync --python 3.13 --frozen` 根据锁文件同步依赖，并使用 Python 3.13。
- `uv run python download_deps.py` 下载 RAGFlow 运行需要的额外依赖资源。

### 五、VS Code 打开目录

VS Code 应该打开项目根目录：

```text
D:\code\workspace\ragflow\ragflow-github\ragflow-main
```

不要只打开 `api` 或 `rag\svr` 子目录，否则 `${workspaceFolder}` 会变成子目录，容易导致 `PYTHONPATH`、配置文件路径和依赖加载异常。

### 六、VS Code Debug 配置

`.vscode/launch.json` 中配置两个调试项：

- `RAGFlow API Server`
- `RAGFlow Task Executor`

实际日常开发推荐：

- API 相关代码：使用 `RAGFlow API Server` 以 Debug 模式启动，可以打断点。
- 后台任务相关代码：需要调试时再单独 Debug `RAGFlow Task Executor`。
- 不建议直接用组合项一次性 Debug 两个服务，因为 RAGFlow 初始化较慢，Windows 上容易出现 debugpy 超时。

API Server 的关键环境变量：

```json
"env": {
  "PYTHONPATH": "${workspaceFolder}",
  "NLTK_DATA": "${workspaceFolder}/nltk_data",
  "PYTHONUTF8": "1"
}
```

### 七、处理 debugpy 启动超时

如果 VS Code 启动 Debug 时出现：

```text
Timed out waiting for debuggee to spawn
```

通常不是 RAGFlow 后端代码已经失败，而是 RAGFlow 首次加载依赖较慢，debugpy 默认等待 60 秒不够。

处理方式：

```powershell
[Environment]::SetEnvironmentVariable("DEBUGPY_PROCESS_SPAWN_TIMEOUT", "300", "User")
```

执行后需要完全重启 VS Code，再重新启动 Debug。

### 八、VS Code Tasks 启动后台任务

为了避免 `Task Executor` 也走 Debug 导致启动慢或超时，可以在 `.vscode/tasks.json` 中配置 VS Code Task。

常用任务：

```text
RAGFlow: API Server
RAGFlow: Task Executor
RAGFlow: Backend Services
```

使用方式：

1. 按 `Ctrl + Shift + P`。
2. 输入并选择 `Tasks: Run Task`。
3. 选择 `RAGFlow: Task Executor` 或 `RAGFlow: Backend Services`。

注意：Tasks 启动的是普通终端进程，不能直接使用 VS Code 断点。需要断点调试时，仍然使用 `Run and Debug`。

推荐组合：

```text
API Server：VS Code Debug 启动
Task Executor：VS Code Task 启动
```

### 九、手动终端启动命令

如果不通过 VS Code，也可以用 PowerShell 手动启动。

启动 API Server：

```powershell
cd D:\code\workspace\ragflow\ragflow-github\ragflow-main
$env:PYTHONPATH=(Get-Location).Path
$env:NLTK_DATA=".\nltk_data"
$env:PYTHONUTF8="1"
uv run python api/ragflow_server.py
```

启动 Task Executor：

```powershell
cd D:\code\workspace\ragflow\ragflow-github\ragflow-main
$env:PYTHONPATH=(Get-Location).Path
$env:NLTK_DATA=".\nltk_data"
$env:PYTHONUTF8="1"
uv run python rag/svr/task_executor.py -i 0
```

两个进程都需要保持运行。停止时在对应终端中按 `Ctrl + C`。

### 十、启动成功判断

API Server 启动成功标志：

```text
RAGFlow server is ready after ...
Running on http://0.0.0.0:9380
```

Task Executor 启动成功标志：

```text
RAGFlow ingestion is ready after ...
```

验证 API Server 版本接口：

```powershell
curl.exe http://127.0.0.1:9380/api/v1/system/version
```

验证健康检查接口：

```powershell
curl.exe http://127.0.0.1:9380/api/v1/system/healthz
```

查看端口是否监听：

```powershell
Get-NetTCPConnection -LocalPort 9380
```

如果浏览器访问 `http://127.0.0.1:9380/` 返回 404，不代表后端启动失败。`9380` 是 API 服务端口，根路径 `/` 本身没有页面。

前端访问地址：

```text
http://127.0.0.1:18087
```

### 十一、常见现象

`Task Executor` 日志中出现：

```text
can't import package 'torch'
```

这通常不是致命错误，只表示当前本地环境没有安装 `torch`，某些依赖 PyTorch 的模型或功能不可用。只要后续出现 `RAGFlow ingestion is ready`，说明 `Task Executor` 已经启动成功。

VS Code 中出现：

```text
KeyboardInterrupt
```

通常表示调试进程被手动取消或中断了。正常启动时进程会一直停留在 `Running on http://0.0.0.0:9380`，不会直接退出。

### 十二、关于 `.vscode` 配置文件

`.vscode/launch.json` 和 `.vscode/tasks.json` 只影响本地 VS Code 开发体验，不会影响 Docker 容器在 Linux 环境中的运行。

除非 Dockerfile 或构建脚本明确把 `.vscode` 复制进镜像并使用其中配置，否则这些文件不会改变线上镜像行为。

前端也需要：
改了哪些源文件-原方法，改成了什么功能、效果
修改了哪些内容

代码修改：git修改类型日志———— 什么功能，改了什么文件代码

## 0.23.1 升级到本地 0.26.0 的验证思路

这次本地升级验证的核心思路是：不删除旧数据，只停止旧容器，先备份 Docker volume，再用 `0.26.0` 的代码、Docker Compose 配置和镜像接管同一组旧数据卷，让新版本启动时完成数据库初始化和迁移。

### 一、整体原则

1. 旧版本容器可以停掉，但不能删除 volume。
2. 升级前必须备份 MySQL、MinIO、Redis、Elasticsearch 的 volume。
3. 不使用 `docker compose down -v`，因为 `-v` 会删除 volume。
4. 使用 `0.26.0` 的 `docker-compose.yml`、`docker/.env` 和 `infiniflow/ragflow:v0.26.0` 镜像启动。
5. 通过 `docker compose -p ragflow0231 ...` 指定同一个 Compose project name，让新版本继续使用原来的 `ragflow0231_*` 数据卷。

### 二、为什么使用 `-p ragflow0231`

`-p` 是 Docker Compose 的 project name 参数。它会影响容器、网络和 volume 的命名。

例如指定：

```powershell
docker compose -p ragflow0231 -f docker/docker-compose.yml up -d
```

Docker Compose 会查找或创建：

```text
ragflow0231-mysql-1
ragflow0231-ragflow-cpu-1
ragflow0231_mysql_data
ragflow0231_minio_data
ragflow0231_redis_data
ragflow0231_esdata01
```

所以升级时的关键不是把 `0.23.1` 的 compose 文件改成 `0.26.0`，而是直接使用 `ragflow-main` 中 `0.26.0` 的 compose 文件，并指定 `-p ragflow0231`，让 `0.26.0` 容器接管原来 `0.23.1` 的数据卷。

### 三、备份 volume 的方式

备份时使用临时 `alpine` 容器，把 Docker volume 只读挂载到容器内的 `/source`，再把本机备份目录挂载到 `/backup`，最后用 `tar` 打包。

示例：

```powershell
docker run --rm `
  -v ragflow0231_mysql_data:/source:ro `
  -v D:\ragflow_backup:/backup `
  alpine `
  tar czf /backup/mysql_backup.tar.gz -C /source .
```

含义：

```text
ragflow0231_mysql_data -> 临时 alpine 容器中的 /source，只读挂载
D:\ragflow_backup     -> 临时 alpine 容器中的 /backup，用来保存备份文件
tar czf               -> 把 /source 中的数据压缩到 /backup/mysql_backup.tar.gz
--rm                  -> 备份完成后删除临时 alpine 容器
```

实际备份的 volume：

```text
ragflow0231_mysql_data -> mysql_backup.tar.gz
ragflow0231_minio_data -> minio_backup.tar.gz
ragflow0231_redis_data -> redis_backup.tar.gz
ragflow0231_esdata01   -> es_backup.tar.gz
```

### 四、升级脚本

升级辅助脚本：

```text
D:\code\workspace\ragflow\ragflow-github\ragflow-main\tools\scripts\upgrade_0231_to_0260.ps1
```

常用命令：

```powershell
cd D:\code\workspace\ragflow\ragflow-github\ragflow-main

.\tools\scripts\upgrade_0231_to_0260.ps1 -Action precheck -ProjectName ragflow0231
.\tools\scripts\upgrade_0231_to_0260.ps1 -Action stop-all -ProjectName ragflow0231
.\tools\scripts\upgrade_0231_to_0260.ps1 -Action backup -ProjectName ragflow0231
.\tools\scripts\upgrade_0231_to_0260.ps1 -Action start-all -ProjectName ragflow0231
.\tools\scripts\upgrade_0231_to_0260.ps1 -Action mysql-dry-run -ProjectName ragflow0231 -MysqlPort 5455
```

脚本中 `-ProjectName ragflow0231` 用来定位和操作 `ragflow0231_*` 这组容器和 volume。

### 五、`docker/.env` 与 `conf/service_conf.yaml` 的区别

`docker/.env` 主要给 Docker Compose 和容器启动使用，决定容器使用什么镜像、服务暴露到宿主机的端口是多少。例如：

```text
RAGFLOW_IMAGE=infiniflow/ragflow:v0.26.0
EXPOSE_MYSQL_PORT=5455
REDIS_PORT=6381
ES_PORT=1200
MINIO_PORT=9000
SVR_WEB_HTTP_PORT=18087
```

`conf/service_conf.yaml` 主要给本地 Python 后端使用。因为本地 API Server / Task Executor 不在 Docker 网络里，不能直接访问 `mysql:3306`、`redis:6379`，需要通过宿主机端口访问：

```yaml
mysql:
  host: localhost
  port: 5455

redis:
  host: 'localhost:6381'

es:
  hosts: 'http://localhost:1200'

minio:
  host: 'localhost:9000'
```

如果是纯 Docker 部署，容器内通常使用 `docker/service_conf.yaml.template` 生成配置；如果是本地调试后端，则需要维护 `conf/service_conf.yaml`。

### 六、升级成功的验证点

升级后至少验证：

```powershell
curl.exe --noproxy "*" http://127.0.0.1:9380/api/v1/system/version
```

期望返回 `v0.26.0`。

同时检查 MySQL：

```text
system_settings 中 mysql_migration.database.version = v0.26.0
tenant_model_provider 表存在
tenant_model_instance 表存在
tenant_model 表存在
user / tenant 等旧核心表仍存在
```

本次本地验证结果：

```text
/api/v1/system/version -> v0.26.0
Web -> HTTP 200
mysql_migration.database.version -> v0.26.0
tenant_model_provider 表存在
```

结论：`0.23.1` 的数据卷可以被本地 `0.26.0` 接管，并由新版本完成表结构和模型配置相关迁移。

## 平台公共模型配置实现思路

### 一、为什么要做平台公共配置

RAGFlow 原有模型配置更偏向“每个用户或租户自己配置模型”。这种方式适合开放式 SaaS 场景，但不完全适合当前内部系统场景。

当前目标是：普通用户登录后应该可以直接开始对话，不需要理解大模型厂商、API Key、Embedding 模型、Rerank 模型等配置项。模型供应商、默认聊天模型、默认向量模型、默认解析参数等公共能力，应该由管理员统一维护。

因此需要把模型配置拆成“平台配置”和“个人配置”两层，再结合 RuoYi 角色做权限控制：

- 平台模型配置：管理员统一维护，作为全系统默认配置。
- 个人模型配置：`admin`、`editor` 等特殊角色可以维护自己的模型配置。
- 普通用户配置：普通用户角色标识为 `common`，只能使用平台配置，不允许修改模型配置。

配置生效优先级固定为：

```text
个人模型配置 > 平台模型配置
```

也就是说，用户有个人配置时优先用个人配置；用户没有个人配置，或者用户是 `common` 普通角色时，统一回退到平台配置。

### 二、整体设计原则

平台公共配置的核心不是新增一个孤立页面，而是要改变 RAGFlow 模型配置的生效逻辑。

需要做到：

1. 管理员可以在统一页面维护平台默认模型。
2. 普通用户登录后无需配置模型即可聊天。
3. `common` 用户不能看到或不能进入个人模型配置入口。
4. `editor`、`admin` 可以配置个人模型，个人配置优先于平台配置。
5. 聊天、知识库解析、向量化、重排等实际调用模型的地方，都应该读取“最终生效配置”，而不是只读取当前用户自己的 tenant 配置。
6. 当平台配置缺失时，后端应该返回明确错误，提示管理员先配置平台默认模型，而不是让普通用户自己去配置。

### 三、后端实现思路

后端建议新增一套“平台配置 + 有效配置”的接口和服务层。

平台配置可以存放在独立表，也可以复用系统配置表。为了后续扩展清晰，推荐使用独立配置结构，例如：

```text
platform_model_config
```

建议字段包括：

| 字段 | 含义 |
| --- | --- |
| id | 主键 |
| chat_model | 默认聊天模型，例如 qwen、deepseek、glm 等 |
| chat_factory | 聊天模型所属供应商 |
| embedding_model | 默认向量模型 |
| embedding_factory | 向量模型所属供应商 |
| rerank_model | 默认重排模型，可为空 |
| rerank_factory | 重排模型所属供应商，可为空 |
| asr_model | 语音识别模型，可为空 |
| image2text_model | 图片理解模型，可为空 |
| tts_model | 语音合成模型，可为空 |
| model_params | 默认模型参数 JSON，例如 temperature、top_p、max_tokens |
| enabled | 是否启用 |
| created_by | 创建人 |
| updated_by | 更新人 |
| create_time | 创建时间 |
| update_time | 更新时间 |

后端服务层建议拆出两个概念：

```text
PlatformModelConfigService
EffectiveModelConfigService
```

`PlatformModelConfigService` 负责平台配置的增删改查，只允许管理员写入。

`EffectiveModelConfigService` 负责计算当前用户最终应该使用哪套配置：

1. 读取当前登录用户的 RuoYi 角色。
2. 如果用户角色包含 `common`，直接读取平台配置。
3. 如果用户角色包含 `admin` 或 `editor`，先查个人配置。
4. 如果个人配置完整，则使用个人配置。
5. 如果个人配置不存在或不完整，则回退平台配置。
6. 如果平台配置也不存在，则返回“平台默认模型未配置”的明确错误。

关键点是：聊天接口、知识库解析接口、Embedding 生成逻辑、Rerank 逻辑不能再只依赖当前 tenant 自己的默认模型字段，而应该通过统一方法获取最终模型配置。

### 四、建议接口设计

平台配置接口：

```text
GET    /api/v1/platform/model-config
PUT    /api/v1/platform/model-config
```

用途：

- `GET`：管理员查看当前平台默认模型配置；`editor` 可只读查看；`common` 可以不开放或只返回必要展示信息。
- `PUT`：仅管理员可调用，用于保存平台默认模型配置。

请求体示例：

```json
{
  "chat_model": "deepseek-chat",
  "chat_factory": "DeepSeek",
  "embedding_model": "bge-m3",
  "embedding_factory": "BAAI",
  "rerank_model": "bge-reranker-v2-m3",
  "rerank_factory": "BAAI",
  "model_params": {
    "temperature": 0.7,
    "top_p": 0.9,
    "max_tokens": 4096
  },
  "enabled": true
}
```

返回体示例：

```json
{
  "code": 0,
  "data": {
    "chat_model": "deepseek-chat",
    "chat_factory": "DeepSeek",
    "embedding_model": "bge-m3",
    "embedding_factory": "BAAI",
    "rerank_model": "bge-reranker-v2-m3",
    "rerank_factory": "BAAI",
    "model_params": {
      "temperature": 0.7,
      "top_p": 0.9,
      "max_tokens": 4096
    },
    "enabled": true,
    "updated_by": "admin",
    "update_time": "2026-06-30 10:00:00"
  }
}
```

最终生效配置接口：

```text
GET /api/v1/models/default/effective
```

用途：

- 前端进入聊天、知识库配置、个人模型配置页时，可以查询当前用户实际会使用的模型配置。
- 后端聊天接口也应该复用同一套服务逻辑，不应该只依赖前端传参。

返回体建议包含配置来源：

```json
{
  "code": 0,
  "data": {
    "source": "platform",
    "editable": false,
    "role": "common",
    "chat_model": "deepseek-chat",
    "chat_factory": "DeepSeek",
    "embedding_model": "bge-m3",
    "embedding_factory": "BAAI",
    "rerank_model": "bge-reranker-v2-m3",
    "rerank_factory": "BAAI",
    "model_params": {
      "temperature": 0.7,
      "top_p": 0.9,
      "max_tokens": 4096
    }
  }
}
```

字段说明：

| 字段 | 含义 |
| --- | --- |
| source | 配置来源，`personal` 表示个人配置，`platform` 表示平台配置 |
| editable | 当前用户是否可以编辑当前配置 |
| role | 当前用户在模型配置场景下的角色标识 |
| chat_model | 实际使用的聊天模型 |
| chat_factory | 聊天模型供应商 |
| embedding_model | 实际使用的向量模型 |
| embedding_factory | 向量模型供应商 |
| rerank_model | 实际使用的重排模型 |
| rerank_factory | 重排模型供应商 |
| model_params | 实际生效的模型参数 |

### 五、前端页面实现思路

前端需要新增或改造一个“模型配置”页面，但页面展示要按角色区分。

建议入口放在系统设置或模型设置模块中，页面内部按权限展示：

| 用户角色 | 页面能力 |
| --- | --- |
| `admin` | 可维护平台模型配置，也可维护个人模型配置 |
| `editor` | 可查看平台模型配置，可维护个人模型配置 |
| `common` | 不展示模型配置入口，或进入后只展示只读的平台配置说明 |

页面结构建议：

```text
模型配置
├── 平台配置
│   ├── 聊天模型
│   ├── 向量模型
│   ├── 重排模型
│   ├── 默认参数
│   └── 保存按钮
└── 个人配置
    ├── 是否启用个人配置
    ├── 聊天模型
    ├── 向量模型
    ├── 重排模型
    ├── 默认参数
    └── 保存按钮
```

前端需要重点处理：

1. 登录后从用户信息中拿到 RuoYi 角色，例如 `common`、`editor`、`admin`。
2. 根据角色决定是否显示模型配置入口。
3. 进入页面时调用 `GET /api/v1/models/default/effective` 展示当前生效配置。
4. 管理员进入平台配置页时调用 `GET /api/v1/platform/model-config` 回显配置。
5. 管理员保存平台配置时调用 `PUT /api/v1/platform/model-config`。
6. `common` 用户不展示保存按钮，不允许修改模型供应商、API Key、模型参数。
7. 聊天页面不要求普通用户先配置模型，只要后端有效配置存在，就可以直接发起对话。

### 六、权限控制要点

权限不能只靠前端隐藏按钮，后端也必须校验。

后端规则建议：

- `common`：只能读取最终生效配置，不能保存平台配置，不能保存个人配置。
- `editor`：可以保存个人模型配置，不能保存平台模型配置。
- `admin`：可以保存平台模型配置，也可以保存个人模型配置。

如果调用方越权，接口应返回明确错误，例如：

```json
{
  "code": 403,
  "message": "当前角色无权修改平台模型配置"
}
```

### 七、和现有 tenant 默认模型的关系

现有 RAGFlow 中，很多地方依赖 `tenant.llm_id`、`tenant.embd_id` 等字段判断默认模型。平台公共配置改造后，不建议立刻删除这些字段。

兼容策略：

1. 保留现有 tenant 默认模型字段，继续支持已有个人配置。
2. 新增平台配置作为兜底配置。
3. 读取默认模型时统一走“有效配置”服务。
4. 老用户已有 tenant 模型配置时，视为个人配置。
5. 新用户没有 tenant 模型配置时，自动使用平台配置。

这样可以避免破坏已有用户的知识库、文件解析和聊天配置，同时让新用户不再被模型配置阻塞。

### 八、验证点

开发完成后至少验证以下场景：

1. 管理员配置平台默认聊天模型和向量模型后，新注册普通用户可以直接聊天。
2. `common` 用户看不到模型配置入口，直接聊天时使用平台配置。
3. `editor` 用户可以配置个人模型，聊天时优先使用个人模型。
4. `editor` 用户删除或停用个人配置后，自动回退平台配置。
5. 平台配置缺失时，普通用户聊天返回明确错误，提示管理员配置平台模型。
6. 后端接口拒绝 `common` 用户保存平台配置或个人配置。
7. 旧用户已有 tenant 默认模型时，继续按旧个人配置生效，不被平台配置覆盖。

一句话总结：平台公共配置的目标是把“能不能聊天”从普通用户身上拿走，交给管理员统一维护；普通用户只负责使用，特殊角色才拥有个性化配置能力。

## RuoYi 登录接入实现思路

### 一、为什么要用 RuoYi 登录替代 RAGFlow 登录

RAGFlow 原生登录更适合独立系统使用，但当前项目已经引入 RuoYi 作为企业后台基础能力，用户、部门、角色、权限都应该以 RuoYi 为准。

因此登录体系的目标是：

1. RuoYi 负责账号、密码、角色、部门、状态、手机号、警号等基础身份信息。
2. RAGFlow 不再单独维护一套独立登录账号体系，只保留和 AI 业务相关的用户映射。
3. 用户登录入口仍然可以是 RAGFlow 前端登录页，但认证动作由 RAGFlow 后端转交给 RuoYi。
4. RAGFlow 登录成功后创建自己的登录态，用于访问 RAGFlow 的知识库、文件、聊天、API Token 等业务接口。
5. 旧 RAGFlow 用户数据必须兼容，不能因为切换登录方式导致原来的知识库、文件、API Token 挂到另一个新账号下面。

一句话理解：RuoYi 是身份源，RAGFlow 是业务系统；RAGFlow 登录时向 RuoYi 验证身份，再把 RuoYi 用户映射成本系统内部用户。

### 二、前端登录接口应该怎么走

前端登录页不建议直接调用 RuoYi 的 `/auth/login`，而是继续调用 RAGFlow 原来的登录接口，例如：

```text
POST /api/v1/auth/login
```

这样做的原因是：

1. RAGFlow 后端需要拿到 RuoYi 登录结果后，创建或匹配 RAGFlow 内部用户。
2. RAGFlow 后端需要生成自己的 token / session，用来访问 RAGFlow 原有接口。
3. RAGFlow 后端需要维护用户和知识库、文件、聊天记录、API Token 等业务数据的关联。
4. 如果前端直接登录 RuoYi，RAGFlow 后端无法完成用户映射和本系统登录态创建。

所以正确链路是：

```text
RAGFlow 前端登录页
        |
        v
RAGFlow /api/v1/auth/login
        |
        v
RuoYi /auth/login
        |
        v
RuoYi /system/user/getInfo
        |
        v
RAGFlow 匹配或创建内部用户
        |
        v
返回 RAGFlow 本地登录凭证作为业务认证值，同时把 RuoYi 原始 token 放到 `ruoyi_access_token`，供需要联动 RuoYi 时使用
```

### 三、service_conf.yaml 配置方式

RAGFlow 后端通过配置决定认证提供方。如果要启用 RuoYi 登录，配置示例：

```yaml
authentication:
  provider: ruoyi
  ruoyi:
    base_url: 'http://127.0.0.1:19999/api'
    login_path: '/auth/login'
    userinfo_path: '/system/user/getInfo'
    logout_path: '/auth/logout'
    timeout: 5
```

字段含义：

| 字段 | 含义 |
| --- | --- |
| provider | 当前认证提供方，设置为 `ruoyi` 时启用 RuoYi 登录 |
| base_url | RuoYi 网关或 Nginx 代理后的统一 API 地址 |
| login_path | RuoYi 登录接口路径 |
| userinfo_path | RuoYi 当前用户信息接口路径 |
| logout_path | RuoYi 登出接口路径 |
| timeout | 调用 RuoYi 接口的超时时间，单位秒 |

本地开发时，如果 Nginx 把 RuoYi 代理到了 `127.0.0.1:19999/api`，就使用本地地址；如果连接远程 RuoYi，则换成远程网关地址。

### 四、登录处理流程

RAGFlow 后端登录接口收到用户名和密码后，按以下流程处理：

1. 读取 `service_conf.yaml` 中的 `authentication.provider`。
2. 如果 provider 是 `ruoyi`，不走 RAGFlow 原生密码校验。
3. 调用 RuoYi 登录接口：

```text
POST {base_url}{login_path}
```

4. RuoYi 登录成功后返回 RuoYi token。
5. RAGFlow 使用该 token 调用 RuoYi 用户信息接口：

```text
GET {base_url}{userinfo_path}
Authorization: Bearer <ruoyi_token>
```

6. RAGFlow 从 `getInfo` 返回结果中读取 `user`、`roles`、`permissions`、`dept` 等信息。
7. RAGFlow 根据字段映射规则匹配或创建本系统内部用户。
8. RAGFlow 更新本地影子用户的登录时间和本地访问标记。
9. 当前落地版本返回 RAGFlow 本地 `access_token` 给前端，并把同一个值放入响应头 `Authorization`。
10. RuoYi 原始 token 作为 `ruoyi_access_token` 返回，前端普通业务请求不依赖它。
11. RAGFlow 后端在 `@login_required` 链路中使用本地登录态得到 `current_user`，再读取同步好的 RuoYi 角色、部门、权限快照做业务权限判断。

### 五、字段映射关系

当前约定的字段映射如下：

| RAGFlow 字段 | RuoYi 字段 | 说明 |
| --- | --- | --- |
| `idCard` | `sys_user.user_name` | 身份证号或统一登录标识，也是登录名，必须唯一 |
| `name` | `sys_user.nick_name` | 用户姓名或昵称 |
| `orgCode` | `sys_user.dept_id` | 用户所属部门 |
| `jh` | `sys_user.police_no` | 警号 |
| `phone` | `sys_user.phonenumber` | 手机号 |
| `ruoyi_user_id` | `sys_user.user_id` | RuoYi 用户主键，用于稳定绑定 |

关键要求：

1. `sys_user.user_name` 必须保证唯一。
2. RAGFlow 中要保存 `ruoyi_user_id`，避免后续只靠姓名、手机号等易变字段关联。
3. 登录名仍按 `idCard` 语义理解，但在 RuoYi 中对应的是 `user_name`。
4. RuoYi 的 `name` 不作为主键，只同步到 RAGFlow 的展示字段。

### 六、旧用户兼容策略

这是切换 RuoYi 登录时最重要的部分。

之前 RAGFlow 已经按旧的 `idCard` 登录逻辑创建过用户，这些用户下面可能已经有：

- 知识库
- 上传文件
- 文件切片
- 聊天记录
- API Token
- 模型配置

如果切换到 RuoYi 登录后直接创建一个新用户，会导致原来的知识库、文件和 Token 仍然挂在旧用户下面，用户登录后看不到自己的历史数据。

因此匹配规则必须是：

1. 优先按 `ruoyi_user_id == sys_user.user_id` 查找 RAGFlow 用户。
2. 如果没有找到，再按 `idCard == sys_user.user_name` 查找旧 RAGFlow 用户。
3. 如果通过 `idCard` 找到旧用户，就补写 `ruoyi_user_id`。
4. 只有前两步都没有找到时，才创建新的 RAGFlow 用户。

伪代码：

```text
ruoyi_user = getInfo(token).user

ragflow_user = find_by_ruoyi_user_id(ruoyi_user.user_id)

if not ragflow_user:
    ragflow_user = find_by_idCard(ruoyi_user.user_name)
    if ragflow_user:
        ragflow_user.ruoyi_user_id = ruoyi_user.user_id
        update_user_mapping(ragflow_user)

if not ragflow_user:
    ragflow_user = create_user_from_ruoyi(ruoyi_user)
```

这样可以保证旧用户登录后仍然回到原来的 RAGFlow 账号，不会丢失历史业务数据。

### 七、角色和部门信息的使用

RuoYi 登录接入后，RAGFlow 可以从 RuoYi 用户信息中拿到角色和部门，为后续权限控制打基础。

典型用途包括：

1. 判断用户是否为 `common`、`editor`、`admin`。
2. 控制普通用户是否允许配置个人模型。
3. 控制知识库是否按角色、部门、人员可见。
4. 控制部门授权是否包含下级部门。
5. 在 RAGFlow 用户表中缓存必要的部门和角色快照，减少每次业务请求都调用 RuoYi 的压力。

注意：RuoYi 仍然是组织和角色的权威来源；RAGFlow 可以缓存，但不能把缓存当成最终管理入口。

### 八、注册入口的处理

RAGFlow 原来有隐藏注册入口，例如登录页按 `Ctrl + I` 进入注册页。

启用 RuoYi 登录后，这个入口不应该再作为正式用户来源，因为它只会创建 RAGFlow 用户，不会同步创建 RuoYi 用户。

建议策略：

1. 生产环境禁用 RAGFlow 自注册入口。
2. 用户新增、停用、改密码、分配角色、调整部门都在 RuoYi 中完成。
3. RAGFlow 只在用户首次通过 RuoYi 登录成功后，自动创建或绑定内部用户。
4. 如果保留注册入口，只能作为开发调试或特殊内部工具，不能作为正式账号来源。

### 九、登出处理

登出时建议同时处理两层登录态：

1. 清理 RAGFlow 自己的 token / session。
2. 如果当前保存了 RuoYi token，可以调用 RuoYi 登出接口：

```text
POST {base_url}{logout_path}
Authorization: Bearer <ruoyi_token>
```

如果 RuoYi token 没有持久保存，至少要保证 RAGFlow 本地登录态被清理。

### 十、验证点

RuoYi 登录改造完成后至少验证：

1. 使用 RuoYi 中存在的账号密码可以登录 RAGFlow。
2. RuoYi 密码错误时，RAGFlow 登录失败并返回明确错误。
3. RuoYi 禁用用户不能登录 RAGFlow。
4. 首次登录的新 RuoYi 用户，会在 RAGFlow 中创建内部用户。
5. 已存在旧 RAGFlow 用户时，能通过 `idCard == sys_user.user_name` 命中旧用户，并补写 `ruoyi_user_id`。
6. 旧用户登录后仍能看到原来的知识库、文件、聊天和 API Token。
7. 当前落地版本中，前端后续业务接口携带 RAGFlow 登录接口返回的本地 `access_token` / `Authorization`；RuoYi 原始 token 保存在 `ruoyi_access_token`，不作为普通 RAGFlow 业务接口主凭证。
8. RuoYi 角色为 `common` 的用户进入系统后，能按普通用户权限使用 RAGFlow。
9. RuoYi 角色为 `editor` 或 `admin` 的用户，能按特殊角色权限使用模型配置等能力。

一句话总结：RuoYi 登录改造的核心不是“把登录接口地址换一下”，而是让 RuoYi 做身份认证源，让 RAGFlow 做业务账号映射和登录态承接，并通过兼容匹配保护旧用户已有数据。

## 2026-07-03 最近一周工程化改动逻辑汇总

### 一、整体架构思路

最近一周的改动可以归纳为一条主线：用 RuoYi 补齐企业后台基础能力，用 RAGFlow 保持 AI、知识库、检索和问答能力。

两者分工如下：

| 系统 | 职责 |
| --- | --- |
| RuoYi | 登录认证、用户、部门、角色、权限、字典等企业基础能力。 |
| RAGFlow | 文档解析、知识库、向量检索、RAG 问答、聊天、模型调用和 AI 业务数据。 |

这次改造不是简单地把登录接口换成 RuoYi，而是形成了完整的企业化链路：

```text
RuoYi 用户身份
  -> RAGFlow 影子用户
  -> RuoYi 角色/部门快照
  -> 模型配置权限
  -> 聊天配置权限
  -> 知识库 ACL 可见范围
  -> RAG 问答运行时权限和配置生效
```

### 二、身份和用户逻辑

当前落地版本中，RuoYi 是身份源，RAGFlow 是业务系统。

登录时：

1. 前端调用 RAGFlow `/api/v1/auth/login`。
2. RAGFlow 调用 RuoYi `/auth/login`。
3. RuoYi 返回 `access_token`。
4. RAGFlow 使用该 token 调用 RuoYi `/system/user/getInfo`。
5. RAGFlow 根据 `ruoyi_user_id` 或 `id_card` 找到或创建本地影子用户。
6. RAGFlow 返回本地 `access_token` 和响应头 `Authorization`，前端后续用它访问 RAGFlow。
7. RuoYi 原始 token 放在 `ruoyi_access_token`，用于后续确实需要调用 RuoYi 的场景。

关键点：

- `ruoyi_user_id` 是稳定绑定字段。
- `id_card` 兼容旧用户，对应 RuoYi `userName`。
- `ruoyi_roles` 用于判断 `admin/editor/common`。
- `org_code`、`org_name` 用于部门归属和 ACL 部门权限。
- `ruoyi_dept_ancestors` 用于判断“包含下级部门”的授权。

### 三、模型配置逻辑

模型配置解决的是“当前用户可以用哪些模型、默认用哪个模型”。

配置范围分三层：

| 范围 | 含义 |
| --- | --- |
| `platform` | 平台统一模型配置，由管理员维护。 |
| `personal` | 个人模型配置，给 `editor/admin` 使用。 |
| `effective` | 最终生效配置，运行时实际读取。 |

角色规则：

| 角色 | 能力 |
| --- | --- |
| `common` | 只能使用平台配置，不允许写模型配置。 |
| `editor` | 可以维护个人配置，不能维护平台配置。 |
| `admin` | 可以维护平台配置和个人配置。 |

核心收益：

- 普通用户不用配置模型也能聊天。
- 管理员可以统一维护默认聊天模型、embedding 模型、rerank 模型等。
- 特殊角色仍可按需要使用个人模型配置。

### 四、聊天配置逻辑

聊天配置解决的是“聊天时使用哪些知识库、Prompt、检索参数和生成参数”。

平台聊天配置保存到 `system_settings` 的 `chat_config.platform` 中；个人聊天配置沿用 `dialog` 表已有字段，通过 `prompt_config._chat_config_source` 标记来源。

配置来源：

| 来源 | 含义 |
| --- | --- |
| `platform` | 使用统一平台聊天配置。 |
| `personal` | 使用当前聊天自己的个性化配置。 |

当前规则：

1. 新建聊天默认使用平台配置。
2. `common` 用户不展示聊天设置入口，也不能写聊天设置字段。
3. `editor` 可以编辑个人配置，也可以切回平台配置。
4. `admin` 可以编辑平台配置和个人配置。
5. 运行时根据用户角色和 `chat_config_source` 计算最终生效配置。

查漏补缺点：

- 平台聊天配置不应该强制绑定平台知识库。实际聊天使用哪些知识库，以用户在聊天对话框中选择的知识库为准。
- 平台配置适合维护默认模型、Prompt、相似度阈值、Top N、rerank 等通用参数。
- 知识库是具体业务上下文，应由用户在聊天中按问题选择，避免所有用户默认带入不相关知识库。

### 五、无知识库通用聊天逻辑

RAGFlow 原逻辑容易把“无知识库聊天”也带入 RAG Prompt，导致用户没选知识库时仍返回“知识库中未找到答案”。

现在逻辑是：

| 场景 | 行为 |
| --- | --- |
| 未选择知识库 | 使用通用聊天 Prompt，移除 `{knowledge}` 参数，不做知识库检索。 |
| 已选择知识库 | 使用 RAG Prompt，保留 `{knowledge}` 参数，执行检索和引用。 |
| 从有知识库切到无知识库 | 清理旧 RAG 空回答，避免历史污染。 |
| 从无知识库切到有知识库 | 自动补回 `knowledge` 参数。 |

最近补充调整：

- 切换有无知识库时不再强制改写 `quote`，引用开关保留用户选择。

### 六、知识库治理逻辑

知识库现在不只是个人资源，而是企业知识资产，需要分类、部门归属、可见范围和只读权限。

新增能力：

| 能力 | 说明 |
| --- | --- |
| 分类 | `category` 来自 RuoYi 字典 `ragflow_kb_category`。 |
| 创建部门 | 知识库创建时写入当前用户 `department_id`、`department_name`。 |
| 文档部门 | 文档上传时写入当前用户 `department_id`、`department_name`。 |
| ACL 分享 | 可以分享给 RuoYi 用户、角色、部门。 |
| 包含下级部门 | 部门分享可通过 `include_children` 覆盖下级部门。 |
| 只读访问 | ACL viewer 可以看和检索，但不能改。 |
| 文档范围 | ACL 可以通过 `document_ids` 限定只分享某些文档。 |

权限规则：

| 用户类型 | 能力 |
| --- | --- |
| owner | 全部读写能力，包括上传、删除、解析、分享。 |
| team 可见用户 | 沿用原 RAGFlow team 可见逻辑。 |
| ACL viewer | 可以查看知识库、文档、检索和聊天引用；不能修改、上传、删除、解析或改分享。 |

查漏补缺点：

- `department_id` 是资源创建部门，不等于 ACL 分享部门。
- `acl_target_type + acl_target_id` 表示“分享给谁”，必须成对出现。
- `file_scope=all` 或空 `document_ids` 表示该 ACL 可看整个知识库。
- `file_scope=selected` 且有 `document_ids` 时，只能看指定文档。
- 前端隐藏按钮只是体验，后端仍必须做 owner/ACL 权限校验。

### 七、前后端职责边界

前端负责：

1. 根据 `ruoyiRoles` 和后端返回的权限字段控制入口展示。
2. 分类、分享对象、聊天配置等都从后端接口读取，不写死业务数据。
3. `readonly=true` 时隐藏或禁用写操作。
4. 新建知识库、上传文档时不提交部门字段。
5. 展示后端返回的明确错误，例如缺少部门。

后端负责：

1. 认证和当前用户解析。
2. 用户、角色、部门快照同步。
3. 模型配置、聊天配置的最终生效计算。
4. 知识库 ACL、文档范围和 owner 权限校验。
5. 部门字段写入和缺部门阻断。
6. 无知识库和有知识库聊天模式归一化。

一句话总结：前端做体验控制，后端做最终规则；RuoYi 提供身份和组织来源，RAGFlow 根据这些身份信息决定模型、聊天、知识库和文档在企业内部如何可见、如何使用、如何回答。

## 2026-07-14 补充：分离前端、统一认证登录态和文件名兼容

### 一、代码位置再次确认

当前工程已经不是单仓前后端都在 `ragflow-main` 的形态：

| 部分 | 代码位置 |
| --- | --- |
| 前端 | `D:\code\workspace\kx-yjqw` |
| 后端 | `D:\code\workspace\ragflow\ragflow-github\ragflow-main` |
| 文档 | `D:\code\workspace\ragflow\ragflow-github\ragflow-main\docs\develop` |

所以后续写前端更改记录时，要以 `kx-yjqw` 仓库为准；写后端更改记录时，才看 `ragflow-main/api`。

### 二、统一认证和登录态的最终理解

之前文档里有一处容易混淆：到底前端后续访问 RAGFlow 时携带 RuoYi token，还是携带 RAGFlow token。

7 月 10 日后的当前落地逻辑是：

1. 统一认证负责让用户进入企业身份体系。
2. 前端拿统一认证 `code`，换 `userTokenId`，再拿统一认证用户信息。
3. 前端把统一认证用户信息同步到 RuoYi 用户体系。
4. 前端触发 RuoYi SSO 登录。
5. RAGFlow 后端调用 RuoYi 登录和 `getInfo`，确认用户身份。
6. RAGFlow 后端同步或创建本地影子用户。
7. RAGFlow 后端返回本地 `access_token`，并写入响应头 `Authorization`。
8. RuoYi 原始 token 放入 `ruoyi_access_token`。
9. 前端后续访问 RAGFlow 知识库、聊天、文件、模型配置等业务接口时，使用 RAGFlow 本地登录态。

一句话：RuoYi 是身份来源，RAGFlow 本地 token 是 RAGFlow 业务接口的主凭证。

字段含义：

| 字段 | 来源 | 用途 |
| --- | --- | --- |
| `code` | 统一认证回调 | 一次性授权码，用来换统一认证 token 信息。 |
| `userTokenId` | 统一认证 `code2token` | 用来查询统一认证用户信息。 |
| `idCard` | 统一认证用户信息 | 映射到 RuoYi `userName`，也是 RAGFlow 兼容旧用户的重要字段。 |
| `access_token` | RAGFlow 登录响应 | RAGFlow 本地业务认证值。 |
| `Authorization` | RAGFlow 登录响应头 | 与 `access_token` 同语义，前端登录态工具会读取它。 |
| `ruoyi_access_token` | RuoYi 登录响应 | RuoYi 原始 token，只在需要继续调用 RuoYi 时使用。 |
| `ruoyi_expires_in` | RuoYi 登录响应 | RuoYi token 的过期时间。 |
| `ruoyi_user_id` | RuoYi 用户信息 | 绑定 RAGFlow 影子用户的稳定主键。 |
| `ruoyi_roles` | RuoYi 用户信息 | 判断 `admin`、`editor`、`common` 等角色。 |
| `ruoyi_permissions` | RuoYi 用户信息 | 判断上传、管理等细粒度权限。 |

### 三、前端这一轮改动的逻辑

前端这一轮的核心不是“换一个登录按钮”，而是把现场使用路径固定下来：

| 改动 | 目的 |
| --- | --- |
| 证书优先登录 | 用户默认走统一认证，减少误入本地密码登录。 |
| `/login#ty` 立即跳转 | 外部入口可以直接进入统一认证授权页。 |
| 隐藏密码登录 | 保留调试入口，但不作为正式入口。 |
| `VITE_SHOW_UNIFIED_AUTH_TEST_LOGIN` | 测试登录按钮只在明确开启时显示。 |
| Chrome 86 polyfill | 兼容现场旧浏览器，避免白屏和样式异常。 |
| 图片 fetch + blob URL | 跨网和鉴权环境下仍能显示聊天引用图片。 |
| 普通用户知识库管理 | 后端创建接口当前允许登录用户调用，前端创建入口需要 `ragflow:knowledge:create`；被分享对象是否可写由 ACL `editor/viewer` 决定。 |
| 只读知识库判断 | 被分享知识库只读，不能靠隐藏按钮代替后端权限。 |

需要记住的前端权限判断：

```text
canUploadKnowledgeFiles(userInfo)
  -> 当前存在有效登录用户

canWriteKnowledgeBase(dataset, currentTenantId)
  -> 优先读取 can_edit
  -> access_level 是 owner / editor
  -> 旧接口缺字段时再按 owner / self / tenant_id 兜底
```

这两个条件经常一起出现：用户有上传能力，不代表可以修改别人的知识库；知识库是自己的，但用户角色没有上传能力，也不应展示上传入口。

### 四、后端这一轮改动的逻辑

后端这一轮的核心是把“展示文件名”和“存储对象 key”分开。

旧逻辑容易出现的问题：

1. `location` 直接等于原始文件名。
2. 文件名太长时，数据库字段和索引保存失败。
3. 文件名包含特殊字符时，对象存储路径不稳定。
4. 文件移动时，展示名和存储路径互相牵连。

新逻辑：

```text
用户看到的名字 -> name
对象存储真实 key -> location
location 由 doc_id / file_id 通过 storage_object_key 生成
```

字段关系：

| 字段 | 正确理解 |
| --- | --- |
| `name` | 展示名，尽量保留用户上传时的原始文件名。 |
| `location` | 存储 key，用来读写 MinIO、本地存储或其他对象存储。 |
| `doc_id` | 文档业务 ID，可以作为生成 `location` 的种子。 |
| `file_id` | 文件管理业务 ID，可以作为生成 `location` 的种子。 |
| `storage_object_key()` | 把业务 ID 或路径种子转成稳定、安全、短的存储 key。 |

这意味着以后排查文件问题时，要先问清楚：

1. 用户界面上看到的文件名是什么，即 `name`。
2. 对象存储里实际读取的 key 是什么，即 `location`。
3. 这个文件是老数据还是新数据，老数据可能仍然存在 `location == name`。

### 五、数据库迁移要点

文件名长度从 `255` 放大到 `1000`，不是单纯改字段长度。

原因是 MySQL 的索引 key 有长度限制，`varchar(1000)` 如果继续使用完整普通索引，可能迁移失败。

当前处理方式：

| 数据库 | 处理方式 |
| --- | --- |
| MySQL / OceanBase | 删除原普通索引，创建前缀索引，例如只索引前 255 字符。 |
| PostgreSQL | 修改字段长度后保留普通索引。 |

涉及字段：

- `document.name`
- `document.location`
- `file.name`
- `file.location`
- `file_commit_item.old_name`
- `file_commit_item.new_name`
- `file_commit_item.old_location`
- `file_commit_item.new_location`

### 六、查漏补缺

这次文档补充后，需要特别记住几个容易误解的点：

1. 前端仓库是 `D:\code\workspace\kx-yjqw`，不是 `ragflow-main\web`。
2. 普通 RAGFlow 业务请求主凭证是 RAGFlow 本地 `access_token`，不是 RuoYi token。
3. `ruoyi_access_token` 不是没用，它用于需要继续调用 RuoYi 的场景，比如 RuoYi 登出或目录联动。
4. 所有已登录用户都可以维护自己的知识库；ACL `editor` 可以维护被分享知识库，ACL `viewer` 仍然只读。
5. ACL viewer 可以看文档，但不能修改文档元数据。
6. 文件的 `name` 和 `location` 不能再混用。
7. 长文件名扩展涉及数据库迁移和索引策略，上线前必须确认迁移执行成功。
8. Chrome 86 兼容是现场约束，不是单纯前端优化。

一句话总结：这一轮改动把企业统一认证的用户入口、RAGFlow 自己的业务登录态、知识库维护权限、旧浏览器兼容、跨网图片展示和长文件名存储稳定性都串了起来；核心目标是让系统在现场环境里可登录、可维护、可展示、可长期保存数据。

## 2026-07-17 补充：Dify 检索、两级 ACL、兼容索引和多 Embedding 总体逻辑

### 一、本阶段形成的总体架构

本阶段不再把 RAGFlow 只看成一个“知识库后台”，而是明确为企业 AI 的检索和权限执行层：

```text
统一认证 / RuoYi
  -> 用户、角色、部门来源
  -> RAGFlow 影子用户和 ACL 主体

Dify
  -> 编排工作流、Agent 和回答流程
  -> 使用短期 rfx_ token 调 RAGFlow 正式检索接口

RAGFlow
  -> 文档解析、向量化、检索、重排
  -> 知识库和文档权限最终判断
  -> 返回稳定 Chunk、来源、图片和预览
```

一句话：RuoYi 负责“你是谁”，RAGFlow 负责“你能查什么、能改什么”，Dify 负责“拿检索结果怎样组织业务流程和回答”。

### 二、Dify 调用 RAGFlow 的完整认证链路

生产链路：

```text
Dify 持有 RuoYi JWT
  -> POST /api/v1/auth/token/exchange
  -> RAGFlow 重新确认并同步 RuoYi 用户
  -> 返回短期 rfx_ token
  -> Dify 调 /api/v1/datasets/search
  -> RAGFlow 执行知识库 ACL、文档 ACL、模型和检索
```

为什么不让 Dify 长期直接使用 RuoYi token：

1. RuoYi token 属于统一认证体系，不应该被所有 RAGFlow 内部逻辑长期依赖。
2. `rfx_` token 生命周期短，泄露后的风险窗口更小。
3. 每次交换都是一次身份同步点，角色、部门变更可以进入 RAGFlow。
4. RAGFlow 可以为 Dify 提供独立、稳定的错误码，不依赖 RuoYi 文案。

关键字段：

| 字段 | 说明 |
| --- | --- |
| `access_token` | Token 交换返回的短期 RAGFlow token。 |
| `expires_in` | token 有效秒数，默认 300 秒。 |
| `X-Request-ID` | Dify 生成并传入，RAGFlow 成功和失败响应都回传。 |
| `error_code` | 稳定业务错误标识，例如 `TOKEN_EXPIRED`、`NO_ACCESSIBLE_DATASET`。 |
| `retryable` | Dify 是否应该自动重试。 |

### 三、正式检索接口的职责边界

正式接口：

```text
POST /api/v1/datasets/search
POST /api/v1/datasets/{dataset_id}/search
```

这两个接口不只是“检索测试”页面的后端，而是生产接口。它们内部必须完成：

1. 请求参数校验。
2. 用户和知识库 ACL 交集。
3. 文档级 ACL 和请求 `doc_ids` 交集。
4. 普通角色兼容知识库映射。
5. Metadata Filter。
6. Embedding、关键词召回、rerank 和可选 KG。
7. 多模型结果合并、去重、排序和响应规范化。
8. Request ID、错误码和重试语义。

因此没有单独增加 `/datasets/search/access-check`。如果 Dify 先调用 access-check 再调用正式检索，两次请求之间权限可能变化，而且容易维护出两套规则。正确做法是正式接口自己做权限判断。

### 四、Chunk 响应为什么要做标准化

RAGFlow 原生检索结果更偏内部实现，例如使用 `chunk_id`、`kb_id`、`docnm_kwd`、`content_with_weight`、`similarity`。Dify 需要稳定、直观的字段，因此增加标准字段，同时暂时保留原字段兼容旧调用方。

标准 Chunk：

| 字段 | 含义 |
| --- | --- |
| `id` | 切片 ID。 |
| `dataset_id/dataset_name` | 知识库 ID 和名称。 |
| `document_id/document_name` | 文档 ID 和展示名称。 |
| `content` | 用于回答的切片正文。 |
| `score` | 0 至 1 的最终相关度。 |
| `metadata` | 文档业务字段和辅助过滤信息。 |
| `positions` | 切片在文档中的位置。 |
| `image_ids` | 切片关联图片。 |

必须记住的契约：

- `chunks`、`doc_aggs`、`labels` 永远是数组。
- 没有标签时是 `labels: []`，不能返回 `null`。
- 结果按分数降序，同一个 Chunk 去重。
- 图片、预览和 Metadata 也必须执行同一文档 ACL，不能只保护主检索接口。

### 五、知识库权限从“所有者/只读”升级为三级

当前有效权限模型：

| 权限 | 能做什么 |
| --- | --- |
| `owner` | 内容、配置、ACL 全部可管理。 |
| `editor` | 可以维护知识库内容和配置，包括上传、解析、删除、文档状态和元数据；不能修改 ACL。 |
| `viewer` | 只能查看、下载和检索，可限制到指定 `document_ids`。 |

需要区分两个概念：

```text
全局角色：admin / editor / common
知识库权限：owner / editor / viewer
```

- 全局 `common` 在后端接口层可以创建自己的知识库，创建后就是 owner；当前前端还要求 `ragflow:knowledge:create` 才展示创建入口。
- 全局角色不直接决定某一个知识库能否修改。
- 某个知识库是否可写，最终看 owner 或该知识库 ACL `editor`。
- RuoYi admin 额外承担平台管理和 ACL 管理职责。

后端返回给前端的最终字段：

| 字段 | 含义 |
| --- | --- |
| `access_level` | `owner/editor/viewer`。 |
| `can_edit` | owner 或 editor 为 `true`。 |
| `readonly` | `not can_edit`。 |
| `creator` | 创建人。 |
| `shared_by` | 分享来源。 |

### 六、为什么普通角色需要兼容索引

场景：

```text
admin/editor 使用个人 Embedding 创建知识库
  -> 分享给 common 用户或普通部门
  -> common 没有这个个人模型的调用权限
  -> ACL 有权限，但查询时无法生成同向量空间的 Query Vector
```

不能简单把平台模型直接用于原索引，因为不同 Embedding 的向量维度和空间含义可能不同。正确做法是重新解析、重新向量化：

```text
原知识库
  -> 选择平台 Embedding 和解析配置
  -> 后台复制文档对象
  -> 建立隐藏兼容知识库
  -> 重新解析和向量化
  -> common 查询时映射到兼容知识库
```

同步状态：

| 状态 | 含义 |
| --- | --- |
| `not_required` | 原库已用平台模型，或没有普通角色分享。 |
| `pending` | 需要同步，或原知识库在上次同步后发生变化。 |
| `syncing` | 正在复制、解析和向量化。 |
| `ready` | 兼容索引可供普通角色查询。 |
| `failed` | 同步或解析失败，需要查看 `error`。 |

这套兼容索引不是数据备份，而是同一份业务资料在另一个允许普通角色使用的向量空间中的检索副本。

### 七、多个知识库使用不同 Embedding 时如何查询

不能把问题只用第一个 Embedding 编码后查询所有知识库。当前逻辑按 Embedding 分组：

```text
所选知识库
  -> 按 embd_id 分组
  -> 每组使用对应 Embedding 编码问题
  -> 每组独立召回
  -> 有 rerank：统一重排
  -> 无 rerank：组内分数 min-max 归一化
  -> 合并、去重、排序
```

专业建议：

1. 混合 Embedding 只是“可以工作”，不代表不同模型原始相似度天然可比较。
2. 生产环境多模型混检应优先配置 rerank。
3. 混合 Embedding 时暂不启用依赖单一向量空间的 KG、reasoning 和向量补引用路径。
4. 前端知识检索工作台目前仍限制同一 Embedding；聊天允许混合 Embedding。后端能力和前端产品策略要分别理解。

### 八、聊天切换为什么必须把选择放进每次请求

之前知识库或模型切换无效，根本原因是界面状态、聊天持久化对象和 Completion 运行时对象可能不同步。

现在采用双重保证：

1. 用户切换知识库或模型时 PATCH 当前聊天，保存持久配置。
2. 发送每一条消息时再次携带当前 `dataset_ids` 和可选 `llm_id`。
3. 后端本次 Completion 临时覆盖 `dia.kb_ids`，并重新计算 Prompt 模式和模型实例。

因此即使缓存刷新或 PATCH 尚未完全反映，当前消息仍使用用户此刻看到的选择。

### 九、前端知识检索状态为什么按用户隔离

前端将检索范围和设置保存在：

```text
ragflow:knowledge-search:v1:{userKey}
```

保存内容：

- 已选知识库快照。
- 检索设置。
- 内部搜索应用 ID。

这样做的原因：

1. 用户刷新页面后保留工作范围。
2. 多用户共用浏览器时不会互相继承知识库选择。
3. 快速连续选择通过版本号和串行同步防止旧请求覆盖新状态。
4. 内部搜索应用被删除后可以自动恢复，不把失效 ID 永久保存在客户端。

### 十、这次问题排查得到的工程结论

1. 503 不一定是 ES 或 Embedding 服务不可用；必须看完整堆栈。此次根因是 ES 查询构造中的 `AssertionError`。
2. 不要使用 `assert` 校验可由请求或运行时组合产生的表达式结构，生产环境应做显式兼容和错误处理。
3. 接口成功但字段类型不稳定，仍然会被 Dify 判定失败；JSON 契约和检索结果同样重要。
4. Request ID 必须贯穿调用方、Nginx、RAGFlow 响应和异常日志。
5. 平台默认 Embedding 与知识库实际建索引 Embedding 不一致时，不能直接替换查询模型；必须重建索引或使用兼容索引。
6. 这次 ES 查询和响应修复不改变历史向量，因此旧数据迁移脚本不需要为此修改。

一句话总结：当前系统已经形成“RuoYi 身份来源、RAGFlow 权限与检索执行、Dify 业务编排、前端负责范围选择和体验控制”的完整边界；后续优化命中率时，应继续在文档解析、切片、召回、rerank 和评测上推进，但不能绕开模型空间一致性和文档级权限这两条底线。

## 2026-07-21 补充：Dify Agent 统一聊天、存储配额和解析一致性

### 一、当前企业 AI 的调用边界

本阶段以后，系统职责可以进一步明确为：

```text
RuoYi
  -> 登录身份、角色、部门、权限码
  -> 决定用户可见的 Dify App

RAGFlow
  -> 知识库、文档、检索和 Chat/Session
  -> 保存 RuoYi 用户快照并执行 ACL
  -> 代理调用 Dify，保护 App API Key
  -> 管理上传配额和解析产物一致性

Dify
  -> Agent、Chat App、Completion、Workflow 编排
  -> 通过 Service API 返回流式结果

独立前端 kx-yjqw
  -> 展示统一聊天页面
  -> 选择知识库、模型、RAGFlow Agent 或 Dify Agent
  -> 管理动态输入、附件和流式交互
```

这里有两种不同的 RAGFlow-Dify 集成方向：

1. **Dify 调 RAGFlow 检索**：Dify 使用短期 `rfx_` token 调 `/datasets/search`。
2. **RAGFlow 调 Dify Agent**：浏览器调 RAGFlow `/dify/...`，RAGFlow 服务端再使用 App Key 调 Dify Service API。

两条链路方向相反，使用的接口、token 和权限判断也不同，排查问题时必须先确认是哪一条。

### 二、知识库创建入口和实际权限不是一回事

当前前端使用 RuoYi 权限码：

```text
ragflow:knowledge:create
```

有权限码时显示创建按钮；没有权限码时仍可进入知识库管理，查看和使用别人分享的知识库。

但当前后端 `POST /api/v1/datasets` 仍然只校验登录态。因此要区分：

- **产品入口控制**：前端权限码决定按钮是否出现。
- **知识库写权限**：创建后由 owner、ACL `editor/viewer` 决定。
- **安全边界**：最终必须由后端校验；当前创建接口还没有补 `ragflow:knowledge:create` 强制校验。

旧结论“所有已登录用户都可以创建知识库”在后端接口层目前仍成立，但前端从 2026-07-17 起只给有权限码的用户展示创建入口。

### 三、为什么要按知识库 owner 计算存储配额

共享知识库可能由 ACL editor 上传资料。如果按操作人计费，会出现 owner 建库、其他人代上传，从而绕开 owner 配额的问题。

当前逻辑：

```text
本次上传
  -> 找到 kb.tenant_id（知识库 owner）
  -> 汇总该 owner 所有自建库文档 size
  -> 读取 RuoYi 参数 ragflow.common.kb.storage.limit.bytes
  -> Redis 锁内检查并写入
```

核心配置：

| 配置 | 含义 |
| --- | --- |
| `KNOWLEDGE_STORAGE_QUOTA_ENABLED` | 是否启用普通用户空间限制。 |
| `ragflow.common.kb.storage.limit.bytes` | RuoYi 中配置的字节上限。 |
| `admin/editor` | 当前不受该限制的角色。 |

前端有空间状态类型和进度组件，但当前知识库列表未展示该组件。无论前端是否展示，上传都必须以后端检查结果为准。

### 四、为什么大 Excel 不应该直接做普通 RAG 文档

Excel 行数很大时，文档解析和向量化会产生大量 Chunk，成本高、更新时间长，也不擅长精确聚合、筛选和计算。

当前上传保护：

- `.xls/.xlsx` 默认最多 `10000` 个非空行，统计所有工作表。
- `RAGFLOW_EXCEL_RAG_MAX_ROWS=0` 可关闭限制。
- 超限在文档、任务和对象存储写入之前拒绝。

工程建议：

- 说明书、制度附件、小型静态表格适合进入 RAG。
- 大量持续更新的结构化数据应进入 MySQL、PostgreSQL 等数据库，由 Dify/RAGFlow Agent 调 API 或 SQL 工具查询。
- RAG 用来解释语义和组织回答，数据库负责精确过滤、排序、聚合和事务。

### 五、解析任务失败后为什么必须清理三类数据

解析过程并不是一次数据库事务，它会跨多个存储：

```text
MySQL Task/Document 状态
Elasticsearch/Infinity 中的 Chunk
MinIO 中的文档和切片图片
```

只把 Task 标成失败是不够的。当前通过 `TaskArtifactCleanupService` 统一清理：

1. 向量库/全文索引中的 Chunk。
2. MinIO 中的解析图片。
3. 文档和知识库累计的 token、Chunk、耗时计数。
4. Task 中可被错误复用的 `chunk_ids/image_ids`。

Task 使用以下字段实现补偿：

| 字段 | 含义 |
| --- | --- |
| `image_ids` | 本任务已经写入对象存储的图片。 |
| `artifact_cleanup_pending` | 是否仍有解析产物等待清理。 |
| `artifact_cleanup_at` | 最近完成清理的时间。 |

即时清理负责正常异常路径，周期清理负责进程崩溃、网络错误等遗漏路径。这是典型的“最终一致性 + 补偿任务”，不能只依赖 `finally`。

### 六、RAGFlow 调 Dify Agent 的安全链路

```text
浏览器
  Authorization: RAGFlow token
  X-RuoYi-Authorization: RuoYi token
       |
       v
RAGFlow /api/v1/dify/...
  -> 校验两个 token 属于同一用户
  -> 按 RuoYi 身份查询 Dify 可见 App
  -> 服务端选择 App API Key
  -> 校验 Dify service_api_url 主机白名单
  -> 注入可信部门/身份证输入
       |
       v
Dify Service API
```

为什么一定经过 RAGFlow：

1. 浏览器不能获得 Dify App API Key。
2. App 是否可见必须由当前 RuoYi 身份实时决定。
3. 部门、身份证等身份字段不能信任浏览器提交值。
4. RAGFlow 需要把 Dify 结果写回自己的 Session，保证历史会话统一。
5. 可以统一 Request ID、上游错误码、重试语义和审计日志。

### 七、Dify App 的统一接口模型

RAGFlow 对前端提供五个接口：

```text
GET  /api/v1/dify/apps
GET  /api/v1/dify/apps/{app_id}/parameters
POST /api/v1/dify/apps/{app_id}/chat-messages
POST /api/v1/dify/apps/{app_id}/files/upload
POST /api/v1/dify/apps/{app_id}/tasks/{task_id}/stop
```

模式映射：

| Dify 模式 | 实际执行接口 |
| --- | --- |
| Chat/Agent | `chat-messages` |
| Completion | `completion-messages` |
| Workflow | `workflows/run` |

动态输入来自 Dify `parameters`。普通字段由用户填写，以下身份字段由 RAGFlow 后端注入：

- `dept_id/department_id`
- `id_card/idcard`

Dify 文件先上传得到 `upload_file_id`，再随本轮消息发送。停止生成使用 SSE 中返回的 `task_id`。

### 八、Dify 会话如何兼容原 RAGFlow 历史记录

Dify 没有单独建一套本地历史表，而是继续写入原 `conversation.message`：

```json
{
  "role": "assistant",
  "content": "Agent 回答",
  "dify_app_id": "app-id",
  "dify_conversation_id": "dify-conversation-id",
  "dify_mode": "agent"
}
```

兼容原则：

- 新字段全部是可选字段。
- 旧消息没有 `dify_*` 字段，仍按普通 RAGFlow 消息展示。
- 打开历史 Session 时，仅在最后消息带 `dify_app_id` 且 App 仍可见时恢复 Dify 选择。
- `dify_conversation_id` 按 `Dify App ID + RAGFlow Session ID` 隔离，避免不同 Session 串上下文。
- 只有完整成功的回答才写入数据库，错误提示不冒充成功历史。

前端历史列表改为读取全部 Chat，再读取各 Chat 下的 Session，并补齐 `chat_id`、按 Session ID 去重。因此新建会话、切换 Chat、重新登录后都能保留原有历史。

### 九、Dify 流式响应的处理原则

RAGFlow 把 Dify SSE 转换为原聊天页面已经支持的事件格式：

- `message/agent_message`：追加可见回答。
- `message_end`：结束 Chat/Agent/Completion。
- `workflow_finished`：提取 Workflow outputs。
- `workflow_paused/human_input_required`：显示等待人工处理。
- `agent_thought`：忽略。
- `<think>...</think>`：过滤，不向最终用户显示模型内部推理。

同时传递 `task_id`、`conversation_id`、`workflow_run_id`、`request_id` 和 `status`。错误体可以附带 `upstream_status/upstream_code/trace_session_id`，方便同时排查浏览器、RAGFlow 和 Dify。

### 十、部署配置要分清 Web 地址和 Console API 地址

| 配置 | 使用方 | 用途 |
| --- | --- | --- |
| `VITE_DIFY_URL` / `conf.json.difyUrl` | 浏览器 | 打开 Dify Web 页面。 |
| `conf/runtime-config.json.difyConsoleApiUrl` | RAGFlow 后端 | 查询可见 App、取得 Service API 信息。 |
| `conf/runtime-config.json.difyPlaintextDebug` | RAGFlow 后端 | 临时打开 Dify 对接明文调试日志，默认 `false`，仅由运行时配置控制，改文件后下一次请求生效。 |
| `conf/runtime-config.json.difyServiceApiAllowedOrigins` | RAGFlow 后端 | 运行时允许的 Dify Service API origin，可使用字符串数组或逗号分隔字符串。 |
| `DIFY_SERVICE_API_ALLOWED_ORIGINS` | RAGFlow 后端 | 通过环境变量额外允许的 Dify Service API origin。 |

生产环境不能只修改前端 `VITE_DIFY_CONSOLE_API_URL` 就认为后端已切换。Agent 代理的实际目标以 RAGFlow 后端 `conf/runtime-config.json` 为准。若 Dify Console API 与应用目录返回的 `service_api_url` 不同源，必须把后者的 origin（协议、主机和端口）加入 `difyServiceApiAllowedOrigins`。

### 十一、测试资产停止跟踪的影响

2026-07-17 前后端仓库都把常见测试路径加入 `.gitignore`，并从当前分支删除了大量已跟踪测试。它不改变运行功能，但会直接影响工程质量：

- 后续修改容易失去自动回归保护。
- 新增测试可能只存在开发者本机，不会随分支交付。
- 无法只看当前仓库判断历史测试覆盖。

需要明确选择一种长期策略：恢复测试文件跟踪，或者把测试放到独立且受版本控制的测试仓库/CI 工程中。对于认证、ACL、Dify 代理、配额和解析清理这类高风险链路，不能长期只依赖手工验证。

### 十二、当前需要继续补强的点

1. 把 `ragflow:knowledge:create` 校验补到后端创建接口，形成真正的前后端一致权限。
2. 决定是否重新在知识库列表展示空间用量；即使不展示，也应在上传超限时保留明确提示。
3. 为 Dify 代理补充稳定自动化测试，覆盖可见 App、API Key 不泄露、SSRF 白名单、SSE、文件和会话落库。
4. 为失败解析清理做真实 ES/MinIO 集成测试，特别关注分页任务迟到写入和进程强制退出。
5. 评估“全部 Chat 并发查询 Session”的数量上限；Chat 很多时可以改为后端统一历史接口，避免前端产生大量请求。

一句话总结：这一阶段把 Dify Agent 从外部页面真正接入了 RAGFlow 会话体系，同时给普通用户自建知识库补上空间治理，并为解析失败建立跨数据库、索引和对象存储的补偿清理机制；系统开始从“功能可用”进入“权限、数据和运行一致性可控”的阶段。

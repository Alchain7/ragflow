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

## v0.26 本地后端调试启动方式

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

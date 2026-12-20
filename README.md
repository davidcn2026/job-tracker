# 投递记录服务

> **状态**：自用中。多用户认证、岗位库（截图录入 + 自动 AI 打分 + 按渠道分组）、
> 简历导入、面试准备与三层追问、面试复盘、联网搜索助手均已上线；
> pytest 测试 + GitHub Actions CI（ruff + pytest + 前端冒烟）。
> 未做：多轮面试的轮次管理、限流、公网部署（见 §6）。
>
> **文档索引**：[接口规范](docs/API.md) · [技术架构与决策](docs/ARCHITECTURE.md) · [待办与已定决策](docs/BACKLOG.md)

## 1. 这是什么

记录我投了哪些公司、现在走到哪一步（待投 / 已投 / 预约面试 / 已面试 / 已挂）。

**解决什么问题**：投递多了以后，Excel 记不住"这家我到底投没投、上次聊到哪一步"。
这个服务让我在手机上就能：

- **对岗位 JD 跑 AI 匹配分析** —— 四档投递建议 + 缺什么核心能力；录岗位支持截图识别
- **按 JD + 我的简历生成面试预测题** —— 自己写答案，AI 只判"漏了哪几条关键点"（不打分），
  再按 事实 → 决策 → 边界 三层追问
- **面试完记下真实被问到的问题** —— 攒成自己的题库，比任何面经都准
- **助手** —— 全局唯一的岗位库管理员，能联网查公司主营，也能读整个岗位库回答问题

## 2. 技术栈

> 与取舍理由见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，接口约定见 [docs/API.md](docs/API.md)。

| 组件 | 用途 |
|---|---|
| Python 3.13 | 语言 |
| FastAPI | 提供 HTTP 接口，自带 `/docs` 交互文档 |
| Uvicorn | 运行 FastAPI 的服务器 |
| **SQLAlchemy 2.0（async）+ aiomysql** | 异步 ORM 与 MySQL 驱动 |
| **Pydantic v2 / pydantic-settings** | 请求校验、统一响应、配置读取 |
| **OpenAI SDK（指向 DeepSeek）** | AI 匹配分析 |
| MySQL 8.0.46 | 存储数据 |
| Docker + Compose | 容器化部署（应用 + 数据库） |
| pytest / pytest-asyncio / httpx | 接口测试（真实 MySQL + monkeypatch 掉 LLM） |
| ruff | 静态检查 |
| GitHub Actions | CI：ruff + pytest + 前端冒烟（MySQL 8 service container） |


## 3. 怎么跑起来

### 3.1 最快：Docker Compose（推荐）

一条命令起完整服务（应用 + MySQL + 自动建表）：

```powershell
Copy-Item .env.example .env      # 然后填 DB_ROOT_PASSWORD / DB_APP_PASSWORD / DEEPSEEK_API_KEY
docker compose up -d --build
```

**它做了什么**：

1. 起一个 `mysql:8.0` 容器，首次启动时**按文件名顺序自动执行 `migrations/001~006`**，建出完整表结构
2. 起应用容器（非 root 用户 `appuser`），等数据库 `healthy` 后才启动
3. 应用通过服务名 `db` 连接数据库（容器网络内部 DNS），**不使用 root 账号**

首次跑完后创建第一个用户（容器里没有注册开关时用这个）：

```powershell
docker compose exec app python create_user.py zyp1 你的密码
```

打开 <http://127.0.0.1:8000/>（前端界面）或 <http://127.0.0.1:8000/docs>（接口文档）验证。

想先塞 10 条演示数据看看界面效果：

```powershell
docker compose cp seed_jobs.py app:/app/seed_jobs.py
docker compose exec app python seed_jobs.py
```

> ⚠️ **注意：容器里的 MySQL 和宿主机的 MySQL 是两个独立的库。**
> 你在宿主机 `job_tracker` 库里已有的数据，容器里**看不到**——容器用的是自己的 `db_data` 卷，
> 只由 `migrations/` 初始化。想把宿主机数据迁过来要单独 `mysqldump` + 导入。

常用命令：

```powershell
docker compose ps                  # 看状态
docker compose logs -f app         # 跟踪应用日志
docker compose down                # 停止（数据保留在 db_data 卷里）
docker compose down -v             # 停止并删除数据卷（会清空数据库）
```

> **注意**：`docker compose down -v` 之后再 `up`，`migrations` 会重新执行一遍——这正好说明迁移文件是自洽的。

### 3.2 本地开发（改代码即时生效）

日常写代码**不要走镜像重建**（改一行要等构建）。有两种方式：

**方式 A：容器里开发（挂载源码 + 热重载）**

仓库里的 `compose.override.yaml` 会自动被加载，所以直接：

```powershell
docker compose up -d
```

此时 `app/`、`frontend/`、`static/` 是 **bind mount** 挂进容器的：
- 改前端 → **刷新浏览器即可**，连重启都不需要
- 改后端 `.py` → uvicorn `--reload` 自动重启（约 1 秒）

> `WATCHFILES_FORCE_POLLING=true` 是必须的：Windows 上的 bind mount 不会可靠传递文件变更事件，
> 靠 inotify 的热重载会失灵，只能改成轮询。

**方式 B：完全不用 Docker（最快）**

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

连宿主机 MySQL（`.env` 里 `DB_HOST=127.0.0.1`），改代码 0.2 秒生效。

> ⚠️ **`compose.override.yaml` 只用于开发。** 生产环境必须显式指定文件，否则会变成热重载 + 挂载源码：
> ```bash
> docker compose -f compose.prod.yaml up -d
> ```
> 一旦命令里出现 `-f`，compose 就不自动加载 `compose.override.yaml`。

### 3.3 本地开发（直连宿主机 MySQL 的建表）

适合改代码时用（有 `--reload` 热重载）：

```powershell
net start MySQL80                                  # 启动本机 MySQL
Copy-Item .env.example .env                        # 填 DB_HOST=127.0.0.1 / DB_USER=root 等
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

表结构用迁移文件建（不要手写 `CREATE TABLE`）：

```powershell
$env:MYSQL_PWD='你的root密码'
$mysql = 'C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe'
& $mysql -u root -e "CREATE DATABASE IF NOT EXISTS job_tracker CHARACTER SET utf8mb4;"
foreach ($f in Get-ChildItem migrations\*.sql | Sort-Object Name) {
  cmd /c "`"$mysql`" -u root --default-character-set=utf8mb4 job_tracker < `"$($f.FullName)`""
}
```

> **为什么用迁移文件而不是手写建表**：表结构有 20+ 列、6 次变更历史，手写必然与实际不符（README 之前那版就是典型例子）。迁移文件是 schema 的唯一真相。

### 3.4 手机访问

| 场景 | 做法 |
|---|---|
| 同一 WiFi | 应用容器已映射 `8000`，用 `ipconfig` 查 WLAN 的 IPv4，访问 `http://<IP>:8000/docs` |
| 异地（临时演示） | 内网穿透（如 cpolar），**但务必先确认 `DEBUG=false`、注册已关闭** |

⚠️ `--host 0.0.0.0`（Docker 里已默认）是手机能访问的前提；只绑 `127.0.0.1` 手机一定打不开。

### 3.5 备份与恢复

`compose.yaml` 里有一个 `backup` 服务：**启动时立刻备一份，之后每 24 小时一次，只保留最近 14 天。**

```powershell
docker compose logs backup          # 看每次备份的结果
ls backups\                         # 备份文件在宿主机这个目录里
```

**备份文件**：`backups/job-tracker-YYYY-MM-DD.sql.gz`（几十 KB）。
它由 `mysqldump --single-transaction` 生成——InnoDB 一致性快照，**不锁表、不影响你正在用**。

**为什么要备份**（不是因为重启会丢数据——重启不会）：

| 真实风险 | 说明 |
|---|---|
| **误操作** | 点错删除、写错 `DELETE`、手滑 `docker compose down -v` |
| Docker 环境重置 | `docker system prune -a --volumes`、重置 Docker Desktop、重装 WSL |
| 迁移 | 换电脑 / 搬到云服务器时，数据锁在 `docker_data.vhdx` 里，**没有 dump 就搬不走** |

**恢复**（注意：`/backup` 只挂在 `backup` 容器上，所以要在那个容器里执行）：

```powershell
# 1. 建一个临时库验证（不要直接覆盖正式库！）
docker compose exec db mysql -u root -p你的root密码 -e "CREATE DATABASE restore_check CHARACTER SET utf8mb4;"

# 2. 把备份灌进去
docker compose exec backup sh -c 'gunzip -c /backup/job-tracker-2026-11-24.sql.gz | mysql -h db -u root -p"$MYSQL_ROOT_PASSWORD" restore_check'

# 3. 比对行数，确认无误后再决定是否覆盖正式库
docker compose exec db mysql -u root -p你的root密码 -e "SELECT COUNT(*) FROM restore_check.jobs;"
```

> **原理**：`mysqldump` 默认不带 `CREATE DATABASE`，所以可以灌进任意库名——这就是为什么能先恢复到 `restore_check` 里检查，而不是直接毁掉正式数据。

> **异地备份**：脚本只把备份放在同一块硬盘上。如果整块盘坏掉，备份和原数据一起没。建议每年手动拷一两次到网盘。

### 3.6 跑测试

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv\Scripts\python.exe -m pytest          # 33 个用例，约 20 秒
.venv\Scripts\ruff.exe check .              # 静态检查
node scripts\smoke-ui.js                     # 前端冒烟（需要 Node）
```

测试用**真实 MySQL**：读 `.env` 的 `DB_*` 连上去，新建 `<库名>_test` 库，
按文件名顺序执行 `migrations/*.sql` —— 迁移文件本身也被测到。
CI 里 MySQL 由 service container 提供（见 `.github/workflows/ci.yml`）。
所有 LLM 调用都用 `monkeypatch` 替换，测试不真调 API。

## 4. 接口

完整接口规范（统一响应结构、状态码、每个字段的含义）见 [docs/API.md](docs/API.md)。
路由都在 `/api/v1` 下，分六组：

| 分组 | 端点 | 要点 |
|---|---|---|
| 认证 | `POST /auth/login`、`POST /auth/register`、`GET /users/me` | token 只存 SHA-256 摘要；30 天过期，剩余不足 7 天时滑动续期 |
| 简历 | `GET/PUT/DELETE /users/me/profile`、`POST /users/me/profile/import` | 导入只解析不保存——解析可能出错，必须让用户确认后再存 |
| 岗位 | `GET/POST /jobs`、`GET/PATCH/DELETE /jobs/{id}`、`POST /jobs/extract`、`POST /jobs/{id}/analyze` | 列表支持 `status` / `source` / `q` 三参数任意组合；新建/改 JD 自动排队分析 |
| 面试准备 | `POST /jobs/{id}/interview-prep`、`GET/POST /jobs/{id}/answers`、`PATCH /jobs/{id}/answers/{hash}` | 生成预测题 → 自写作答 → AI 判漏点 → 三层追问（事实/决策/边界） |
| 面试复盘 | `GET/POST /jobs/{id}/interviews`、`PATCH/DELETE /jobs/{id}/interviews/{rid}` | 记录真实被问到的问题，记完自动把岗位状态推进到「已面试」 |
| 助手 | `GET/POST/DELETE /assistant/messages` | 全局唯一的岗位库管理员，带联网搜索工具 |

**状态码约定**：`200` 成功、`201` 创建、`401` 未认证/过期、`404` 不存在**或不属于当前用户**（两者不区分，避免泄露存在性）、`409` 冲突（同渠道重复录入、已打过分等）、`422` 参数校验失败、`503` 上游 LLM 不可用。

## 5. 数据库设计

表结构以 `migrations/*.sql` 为准（按文件名顺序执行，目前 17 个迁移）。完整 DDL 见 [docs/API.md](docs/API.md) 附录 A。

| 表 | 存什么 | 关键约束 |
|---|---|---|
| `users` | 账号 + 简历纯文本 | `name` 唯一；`token` 存 SHA-256 摘要、唯一 |
| `jobs` | 一个岗位一行：基本信息 + JD 原文 + AI 评分结论（`match_score` / `verdict` / `analysis`） | 唯一键 `(user_id, company, position, source)` |
| `assistant_messages` | 助手对话，含 `role=tool` 的工具调用记录 | 按 `user_id` 隔离 |
| `interview_records` | 一次真实面试：时间、结果、整体反思 | 一次面试一行 |
| `interview_questions` | 那次面试被问到的问题 + 我的表现 + 该补什么 | 外键→`interview_records.id`，`ON DELETE CASCADE` |
| `interview_answers` | 练习作答：答案、AI 对关键点的判断、追问深度、历史轮次 | 唯一键 `(user_id, job_id, question_hash)` |

**为什么唯一键包含 `source`**：同一岗位可能在 Boss直聘看到、又通过本校宣讲会投，这是两条真实的投递记录（跟进方式不同）。约束用来防误操作，不用来限制业务行为。

**为什么面试问题单独一张表**：将来要做「跨岗位看所有被问过的 Redis 问题」，JSON 字段做不到聚合查询。

**为什么用题目文本 hash 定位答案**：重新生成面试题后顺序会变，但题目文本不变时 hash 不变，答案能找回来。

**为什么所有查询都强制带 `user_id`**：没有「按 id 直接查」的入口，越权一律 404。

**AI 结果为什么存 JSON 字符串**：当前只有展示和回看两种用途；等要按分数分布统计时再考虑拆列。

## 6. 已知限制

| 限制 | 为什么是问题 | 打算怎么改 |
|---|---|---|
| 一个岗位只记录一种「面试状态」 | 多轮面试（一面、二面）无法逐轮记录 | 表已按一次面试一行设计，界面的轮次管理待做 |
| 没有登录限流 | 暴力破解、刷 token | P1：登录 + AI 调用按用户限流 |
| LLM 输入未做注入隔离 | JD/简历里的文本可能被模型当指令执行 | P1：用标签隔离 + system 声明「标签内是数据不是指令」 |
| 没有 `status_log` | 状态变化的历史查不到 | P1：主表存现状、流水表存历史 |
| 只能在局域网访问 | 别人用不了 | 部署到云服务器 + Caddy 自动 HTTPS |
| 前端没有自动化测试 | 改坏只能靠手点 | 已有冒烟脚本（`node scripts/smoke-ui.js`），覆盖详情页渲染 |

## 7. 踩过的坑（真实记录）

**1. MySQL 的 root 密码“改了不生效”**

- 现象：改完密码，重启服务后又变回旧密码。
- 根因：`my.ini` 里有一行 `init-file=C:/mysql-init.txt`，每次启动都会执行这个文件里的
  `ALTER USER ... IDENTIFIED BY ...`，把密码重置回去。
- 教训：**改配置前先备份，改完立刻验证**（读一遍文件、重启一次确认）。配置文件里的
  `init-file` 这类"启动时执行"的选项，优先级高于你以为的一切。

**2. 命令行参数里的中文路径被截断**

- 现象：`--init-file="D:\python\后端\reset.sql"` 传进去，报错说文件 `D:\python\` 不存在。
- 根因：路径里的中文在传给原生程序时被丢掉，只剩前半截。
- 教训：**工具报“文件找不到”而你确信路径没错时，先怀疑中文或空格**。

**3. 把客户端错误当成了服务器错误**

- 现象：访问不存在的 id，页面显示 `500 Internal Server Error`。
- 根因：只写了一个 `except Exception`，把本该是 `404` 的情况也包成了 `500`。
- 教训：**`404` 是客户端的错，`500` 才是服务器的错**；异常要按具体类型分支，
  且“具体”的 `except` 必须写在“笼统”的前面。

**4. GUI 的表列表是缓存**

- 现象：`CREATE TABLE` 成功了，Workbench 的树里看不到。
- 根因：Workbench 显示的是上次同步的快照，不是实时状态。
- 教训：**`SHOW TABLES;` 才是数据库此刻的真相**，别急着怀疑自己没建成功。

## 8. 设计决策

| 选择 | 为什么 |
|---|---|
| FastAPI | 自带请求体校验和交互文档，写接口省掉大量样板代码 |
| SQLAlchemy 2.0 async + aiomysql | 和 FastAPI 的异步一致；`Mapped[T]` 让模型即文档 |
| 手写 SQL 迁移（`migrations/NNN.sql`） | 结构变更可追溯、可重放；编号即执行顺序，执行过的不改 |
| 事务边界放在依赖层 | 一次请求一个事务，crud 只 flush（见 `app/db/session.py` 注释） |
| AI 分析放后台任务 | 一次分析 2~10 秒，不该阻塞「保存」按钮 |
| 后台任务用独立会话 | 请求的 session 在任务结束前就关闭了；所以排任务前必须先提交 |
| 不出「无效/有效」以外的评分 | 评估只判关键点覆盖（covered/wrong/missing），不打分——分数是虚假的精确 |
| 追问固定三层 | 可预测、降方差、天然收口（事实→决策→边界） |
| 只对原题生成关键点 | 追问不是独立题目；原题才有依据、关键点、参考答案 |
| 「可能的追问」字段不进 UI | 那是模型猜的，真实追问是从你的回答生成的，两者几乎不会一样 |
| 截图导入只返回草稿不写库 | 模型看错时用户能当场发现，而不是错误数据静默进库 |

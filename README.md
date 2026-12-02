# 社区自行车停放架改造布点

海杏街道慢行巡查组的三人停车点维护班的纯后端工作流。巡查员按尺寸记录不同架型的停放计数，并量各点可用侧向空间。仅按当天满位数换架会重复热销架型，车架和车体尺寸有不同组合，小巷空间还可能挡住建议架型。交接架型与尺寸的低维对应图和相对点位匹配度，再按走道净宽、多点公平和当班试装预算生成点位卡。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18304/healthz
curl --fail http://127.0.0.1:18304/api/workflow
```

直接访问 API 使用端口 19304，通过网关使用 18304，PostgreSQL 映射至 17804。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `haixing-bike-rack-pilot-w39.json` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-bike-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/rack-size-counts` 定位 `haixing-bike-rack-pilot-w39.json`。自有批次通过 `POST /api/rack-size-counts` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 列联表对应分析（CA） 指标 `retained_inertia_share`。门槛为 ≥ 0.82，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18304/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-bike-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/rack-pilot-placements?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

按架型和车辆尺寸将停放次数汇总成四行五列的列联表。对联合频率减去行列边际的乘积，再按边际平方根进行卡方标准化。SVD 提取指定维数，输出架型和车体大小主坐标，以及重建后相对于独立基线的过度代表量。发布检查所选维度解释的惯量占比。若类别没有观察、列联表接近完全独立或秩不足，任务报错。

在每个停车点按本点车辆尺寸占比求架型相对匹配值。先排除宽度不足、观察不足和匹配值非正的候选。每点只保留最匹配的一种现成架型，试装时优先轮换已经安排数量较少的架型，以便首班覆盖不同条件。容量单位是一台架在一个点的临时试摆，输出剩余净空、延期和没有支持架型的地点。匹配值用于本社区试摆，仅反映观察分布，不代表操控停车行为会发生因果变化。

180 行样本含六个点，覆盖工作日的四类架型与五类尺寸，周末按点位轮换抽查一半架型。复核总体反演、宽度限制、稀疏输入、重复调查格以及预算限制。默认保留二维，传一维可查看压缩后保留的惯量。

## 班次排产、补测重排与领架交接

审批通过的运行确定本批**沿用的对应分析维数**（`parameters.dimensions`）。班次子系统在其之上实现逐场留出（leave-one-site-out）稳健排产与单据/库存闭环，所有写接口要求 `analyst` 令牌，读接口对任意已登录角色开放；同一套路由同时挂在规范前缀 `/api/shifts`、`/api/orders` 与说明性别名 `/api/rack-pilot-shifts`、`/api/rack-pilot-orders` 下。

1. `POST /api/shifts` 以 `{name, run_id, budget, inventory}` 开班：`run_id` 必须已有 `approve` 复核；`budget` 是本班试摆点位总数上限（含已领架），`inventory` 是 `{compact_post, angled_rail, standard_loop, cargo_bay}` 的分型库存（缺省为 0，各 0–500）。
2. 排产先对每个停车点 `h` 剔除该点全部观测、用**同一维数**重拟合 CA，再用重拟合的过度代表量与该点尺寸占比重算每个架型的匹配分，得到每个留出折的全场分值矩阵。仅净宽合格（`required_width_cm <= available_width_cm`）的架型进入候选；每点至多一个架型。
3. 目标为字典序：先用最大流求分型库存与预算下**最多可排点数**，再在等点数方案中做精确分枝定界（小实例与穷举预言机一致），最大化 `min_f Σ_ placements score_f(site, rack)`，即各次重算中最低的整班总分。响应 `current_plan` 含 `fold_scores`、`score_matrix`、`items`（带每折分值）、`fold_totals`、`min_total_score`、`maximin_fold`、`inventory_usage` 与求解统计。`POST /api/shifts/preview` 可在不落库的情况下用已批准运行和可选 `supplement_dataset_ids` 试算。
4. 任一留出折因零边际、秩不足等算不出分，计划版本记为 `scorable=false`，班次置 `halted`（`halt_code=holdout_score_unavailable`），此时 `POST /api/shifts/{id}/orders` 返回 `409 new_orders_halted`，即停发新单。
5. `POST /api/shifts/{id}/orders` 按当前可算分计划的待排项发单（幂等：同一计划项重复发单返回同一批单）；`GET /api/shifts/{id}/orders` 查单。
6. `POST /api/shifts/{id}/supplements` 做补测入账并**立即重排**：可传已导入批次 `dataset_id`，或直接传 `{name, rows, note}`（行仍受观测字段约束，补测批次不受 35 行下限限制）。补测按入账顺序生成单调 `seq`；重排事务持有班次行锁，与领架串行化。重排成功后：旧版本所有未领单据置 `voided`（旧单没领的不能再领，领旧单返回 `409 order_superseded`）；已领架作为 `fixed` 项强制留在原点，仍占分型库存并计入每个折的整班总分；随后可为新版本待排项发新单。同一补测批次重复入账返回 `409 supplement_already_recorded`。`POST /api/shifts/{id}/replan` 可在不新增补测时手动重算。
7. `POST /api/orders/{order_id}/pickup`（可带 `Idempotency-Key`）领架：在同一事务内锁班次行、锁单据行，校验单据属于当前有效计划且状态为 `issued`，写入唯一 `rack_pickups`（`order_id` 唯一）与 `rack_inventory_ledger`（每单一条 −1 扣减），并把单据置 `picked`。并发或重试（无论是否换键）命中已有领架记录时直接回读首次结果，**不重复扣库存**；回读体 `pickup.plan` 与 `pickup.min_total_score` 是**领架当时**的计划快照和最低分，之后补测重排不改变该回读。`GET /api/orders/{order_id}` 提供同样的回读。`GET /api/shifts/{id}` 的 `inventory_status` 给出每型 `stock/picked/remaining`。

本地端到端核对脚本覆盖：种子数据 d=2 运行与 approve、六场留出最优排法（`clinic_back/library_lane→compact_post`、`hall_north/studio_row→standard_loop`、`market_west/plaza_edge→cargo_bay`，最低折总分约 3.467071）、领架幂等与库存、补测重排后旧单作废/已领固定、补测与领架并发的两种线性化、同单并发八次只扣一次、不可算分留出停发新单、角色 401/403 与别名路由。领域规则测试见 `backend/tests/test_shift_domain.py`（`cd backend && pytest`）。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `site` | 类别字符串 |
| `rack_type` | 类别字符串 |
| `bike_size` | 类别字符串 |
| `survey` | 类别字符串 |
| `visits` | 0–500 |
| `available_width_cm` | 40–300 |

调优字段为 `dimensions`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT

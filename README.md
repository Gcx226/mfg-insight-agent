# Mfg Insight Agent — M1~M6：完整的生产数据智能问答 Agent

六个里程碑全部完成：数据地基 → LLM 管道 → Text2SQL → 口径语义层 → LangGraph 编排与异常检测 → 评测与可观测。

- **M1（无 LLM）**：数据模型、口径陷阱、聚合基线
- **M2**：`/ask` SSE 流式管道——意图抽取 + 多轮合并
- **M3**：**Text2SQL 核心链路**——模型生成 SQL + AST 只读校验 + 自纠错 + 失败降级
- **M4**：**指标口径语义层**——口径知识库（歧义/未登记/未上线三种状态）+ 混合检索 + schema 按指标路由
- **M5**：**LangGraph 状态机编排 + 异常检测工具 + 对话记忆**——查出 L3 注入 14 天的真异常；短期记忆 + 摘要压缩
- **M6**：**golden set 评测 + 全链路 trace + 部署**——32 条用例回归跑分（意图/参数/数值/拒答/异常/知识问答六维度）；SSE trace 事件；docker compose
- **M4 增强（RAG 接入）**：检索真正参与主流程——意图前候选召回、SQL 提示注入口径知识、知识问答路线（带出处）；三处检索异常均退回原路径

## 跑起来

```bash
cd mfg-insight-agent
python -m venv .venv
source .venv/Scripts/activate        # PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest -v                            # 133 个用例
uvicorn app.main:app --reload        # 首次启动自动灌 90 天演示数据
```

**不需要 API key**：没有 `LLM_API_KEY` 时自动用 MockProvider（意图/SQL/叙述全罐头）+ HashEmbedding（确定性向量），全链路可跑可测。

- **业务前台**：http://127.0.0.1:8000/ （聊天式问答，支持多轮追问与执行详情）
- **接口调试文档**：http://127.0.0.1:8000/docs

> 端口被占用时换端口启动：`uvicorn app.main:app --reload --port 8001`，并相应访问 8001。

## Web 前台

`app/static/index.html` 是由 FastAPI 同源托管的零依赖单页应用，无需 Node/npm 构建：

- 欢迎页含**数据概览统计卡**（批次/覆盖天数/产线/产品，来自 /summary）
- 每轮回答带**阶段步骤条**（意图 → 口径 → SQL → 数据 → 结论），事件到达实时点亮
- 执行详情面板：意图 chips、口径公式、**SQL 一键复制**、结果表格与**趋势迷你图**（SVG sparkline）、调用轨迹
- 使用 `fetch + ReadableStream` 增量消费 SSE（POST 不能用原生 EventSource）
- **对话持久化**：消息落 `chat_messages` 表；侧栏历史会话列表可点击恢复；
  刷新/重启后自动回到上次会话，且**追问上下文不断**（内存 SessionStore 丢了会从库冷恢复意图与历史）
- 自动携带 `session_id` 支持追问；“新建会话”重置上下文
- 模型输出统一用 `textContent` 渲染，避免回答中的 HTML 被执行
- 桌面侧栏 + 移动端自适应；不依赖任何外部 CDN 资源

另：演示数据是"快照式"的，**启动时若发现最新记录日期早于今天会自动重灌**（`main.py` lifespan），保证“现在的 WIP”这类时点问法永远有数据。

PowerShell 下也可以直接打开 http://127.0.0.1:8000/ 操作，避免 curl 的 JSON 转义问题。

## 评测与回归（M6）

```bash
pytest tests/test_eval.py      # 32 条 golden set 回归：任何管道改动退化立刻变红
python -m evals.runner         # CLI 跑分：分维度通过率 + evals/report.md
```

当前基线（Mock/理想模型，测的是管道）：**32/32 通过**——意图识别 20/20、参数解析 19/19、
数值正确（对标手写查询）14/14、拒答正确 6/6、异常检测 3/3、知识问答 2/2。
设 `LLM_API_KEY` 后同一份用例切真实模型重跑，即测模型本身（用例零改动 —— 分层评测）：

```bash
python -m evals.runner --real     # 写 evals/report_real_<模型>.md
```

真实模型基线（deepseek-flash）：

```bash
python -m evals.runner --real --tag <标签>   # 报告写 evals/report_real_<模型>_<标签>.md
```

| 版本 | 通过 | 报告 |
|------|------|------|
| 修复前（2026-12-07） | 21/30（70%） | `evals/report_real_deepseek-flash_before.md` |
| 修复后（2026-12-08） | 30/30（100%） | `evals/report_real_deepseek-flash_after.md` |
| **RAG 接线后（2026-12-14）** | **32/32（100%）** | `evals/report_real_deepseek-flash_rag_final.md` |
| **纯 BM25 + 别名补齐（2026-12-14）** | **32/32（100%）** | `evals/report_real_deepseek-flash_bmalias.md` |

上表前两行是**历史 30 条用例**的模型基线（RAG 接线前），最后一行才是当前 32 条（多 2 条知识问答）的成绩。
接线过程中真实模型一度 30/32：裸"最近"被模型当成 last_7_days（7 天窗口内全是异常日，基线被污染→漏报），
以及知识问答在资料部分覆盖时不给出处。两处都已收紧：**裸"最近"不换算成 7 天**、**有证据就必须引用**；
另有 golden 断言曾写死「Mock 知识问答」文案（Mock 绿、真实模型必红），已改成模型无关的"返工"。

修复前的 9 条失败及对应处理：

1. **时间解析（3 条）**：「上个月」没有对应的相对时间写法；「2020年初」没被解析成日期，查成了最新快照；
   「12 月 5 号」被猜成 2024 年。处理：意图提示词补充「上个月」的写法和日期范围的例子，
   并把今天日期传给模型（`extract_intent(..., today=)`）
2. **输出列不固定（4 条，产量类）**：SQL 正确但少返回合格数列。处理：每个指标约定必须输出的列
   （`REQUIRED_COLUMNS`），写进提示词，执行后检查，缺列则回灌自纠错
3. **追问时 SQL 丢掉产线过滤（1 条，偶发）**：处理：新增过滤条件完整性检查（`check_scope`），
   意图里有产线而 SQL 没有产线条件时，判为失败并回灌纠正

使用这份基线时要知道的三点：

- 30 条用例各只跑了一次。第 3 类问题是偶发的，修复后这次运行没有复现，
  所以它是否被拦住只有脚本化测试（`tests/test_sql_contract.py`）证明，没有真实模型的证据
- 提示词里的日期例子用了一个测试问题的原话（「2020年初」），这条用例通过不能算独立证据
- 这 30 条问题参与了修复过程，对新问题的通过率会低于 100%

## 问答（M2 核心）

```bash
# 第一轮
curl -N -X POST http://127.0.0.1:8000/api/v1/ask \
  -H "Content-Type: application/json" \
  -d '{"question":"L3 最近一周的良率"}'

# 记下返回的 session_id，追问（继承 L3 + 时间窗口）
curl -N -X POST http://127.0.0.1:8000/api/v1/ask \
  -H "Content-Type: application/json" \
  -d '{"question":"按产线分呢","session_id":"<上一轮的id>"}'
```

SSE 事件流（按序）：

| 事件 | 含义 |
|------|------|
| session | 会话 id（追问时带上） |
| intent | 解析后的意图：指标/时间窗口/产线/分组 |
| caliber | **M4 新增**：命中的口径定义（公式/说明/相关表） |
| sql | 生成并校验后的 SQL + 代码注入的参数 + 自纠错轮次 |
| data | 查询结果行（上限 200 行） |
| answer | 自然语言回答（LLM 叙述，失败降级模板） |
| trace | **M6 新增**：本次问答的 LLM 调用数/耗时/token 估算/span 明细 |
| error / done | 异常兜底 / 结束 |

## 语义层接口（M4）

```bash
# 口径混合检索（BM25 + 向量 RRF；离线模式只用字面召回，避免哈希碰撞造出假邻居）
curl "http://127.0.0.1:8000/api/v1/semantic/search?q=%E5%90%88%E6%A0%BC%E7%8E%87"
# 全量口径目录（数据治理视图）
curl "http://127.0.0.1:8000/api/v1/semantic/catalog"
# 向量服务状态：是否降级、熔断是否打开、最近错误（服务中途挂掉也会如实上报）
curl "http://127.0.0.1:8000/api/v1/semantic/status"
```

### 检索接进主流程（RAG，2026-12-14）

| 接线点 | 行为 | 失败时 |
|--------|------|--------|
| 意图识别前 | 先检索出候选指标（+别名精确命中保底 + `knowledge` 路由常驻），prompt 只列候选；候选不是硬闸，模型仍可选词表内其他登记指标 | 检索异常 → 退回全量词表 |
| SQL 生成 | 注入指标涉及表的数据字典 + 与问题相关的口径片段，带 5000 字符预算；**检索知识不得覆盖硬规则**（旧口径文档不能推翻当前校验） | 检索异常 → 退回原 SQL prompt |
| 知识问答 | 问定义/规则/区别（"良率怎么算""返工件算不算合格"）走独立路线：检索证据 → LLM 带出处回答 → 出处集合校验 → 失败重试 → 原文摘录兜底；无证据明说"没有找到"，不调用 LLM | 无检索证据 → 直接答"没有找到" |

知识问答的 `/ask` 事件序列：`session -> intent -> sources -> answer -> trace -> done`；
前端把 `sources` 渲染成可点开的资料卡片（标题/分类/id），出处出现在人看的地方而不只躺在 JSON 里。
问答知识不写入查询上下文——问完"良率怎么算"，下一句"按产线分呢"不会被 `knowledge` 路由污染。

```bash
curl -N -X POST http://127.0.0.1:8000/api/v1/ask \
  -H 'Content-Type: application/json' -d '{"question":"良率怎么算"}'
# -> sources: [{id,title,category}, ...] + answer（逐条引用来源）
```

#### 为什么暂不配 Embeddings 端点（2026-12-14 决策）

当前语料只有 **16 条知识文档 + 10 个指标条目**，纯 BM25 实测 8 种问法 7 种召回正确；
唯一漏的"一次通过率怎么算"是**别名缺失**而不是语义召回能力不足——已在 `catalog.py`
给 `fpy` 补别名，并新增 `kb-fpy-def` 专文 + 回归测试。DeepSeek 的 key 不能复用作
embeddings（不同端点），硬配只会启动探测失败后自动降级，零收益；所以保持纯 BM25，
零依赖、零费用，真实模型评测仍是 32/32。

知识问答的证据门槛即使接了真向量也要求"标题主题相关或字面分够高"，向量解决不了
"检索不到明说没有"，主要收益在候选召回和 SQL 知识注入的同义改写。什么时候再考虑：
真实问答日志里同义改写占比很高、且补别名/文档已到维护上限；届时用智谱 `embedding-3`
或阿里 `text-embedding-v3`，只加 `EMBEDDING_BASE_URL/API_KEY/MODEL` 三个环境变量，
代码不用改，接好用 `GET /api/v1/semantic/status` 看 `semantic/degraded/circuit_open`。

**语料维护纪律**：新文档正文不要复述"怎么算"这类通用问法——实测一旦写进去，
"设备稼动率怎么算"就会因通用词命中被当成有证据，把假证据放回主流程。

问异常（M5 上线，查出注入 14 天的 L3 劣化）：

```bash
curl -N -X POST .../api/v1/ask -d '{"question":"L3 最近有什么异常"}'
# -> caliber(检测口径) + data(14 个异常日: z/基线/环比) + answer(带建议的报告)
```

试这三问，看口径状态机的三种拦截：

```bash
curl -N -X POST .../api/v1/ask -d '{"question":"上周的合格率怎么样"}'   # 歧义 -> 反问口径
curl -N -X POST .../api/v1/ask -d '{"question":"交付达成率怎么样"}'    # 未登记 -> 拒答引导
curl -N -X POST .../api/v1/ask -d '{"question":"L3 最近一周的良率"}'    # 正常 -> caliber+sql+data
```

## M5 的五个设计（LangGraph + 异常 + 记忆）

1. **状态机编排**（`agents/graph.py`）：`意图 -> 口径闸门 -> (异常检测 | Text2SQL) -> 叙述`，条件路由显式声明——可审查、可测试；graph 完全不知道 SSE 存在（编排与传输解耦，换 WebSocket 图不动）。回答"Agent vs workflow 边界"的最佳素材：取数是确定性流程，越确定越可控
2. **确定性异常检测器**（`services/anomaly_service.py`）：三种口径任一命中即标记（稳健 3σ / 基线倍率 ×2.5 / 环比 ×3）。**用中位数/MAD 而不是均值/方差**——异常点会污染均值（掩蔽效应），稳健基线在异常已存在的数据里依然干净（实测基线 1.8%，异常日 8~14%，z=16~22）。告警数字可复现可审计，不走 LLM
3. **数据不足不下结论**：每线样本 < 5 天直接跳过，不给统计结论
4. **对话记忆分层**（`agents/history.py`）：短期窗口保留最近 5 轮原始问答（叙述上下文）；超窗 LLM 摘要压缩（失败降级截断）。查询上下文走 intent merge（确定性），叙述上下文走 history（连贯性）——两层职责分开
5. **副作用前移**：会话/历史写入紧跟对应事件而不是攒到流末尾——SSE 客户端断开会取消生成器，末尾写操作会静默丢失（实测发现并修复：截断流后追问依然继承上下文）

## 切换到真实模型

**推荐：写进 `.env` 文件**（复制 `.env.example` 填 key 即可，已验证自动生效；文件已在 .gitignore）：

```bash
cp .env.example .env
# 编辑 .env，三选一：DeepSeek（推荐）/ 智谱 / 阿里，模板里都写好了
uvicorn app.main:app --reload
```

或者临时用环境变量（优先级高于 .env）：

```bash
export LLM_API_KEY=sk-xxx
export LLM_BASE_URL=https://api.deepseek.com/v1
uvicorn app.main:app --reload
```

强制走 Mock（离线演示）：`LLM_PROVIDER=mock`。填了 key 后重跑 `python -m evals.runner`，
同一份 golden set 即得到模型侧的真实通过率。

## M2 的五个工程决策（面试点）

1. **Provider 抽象**：业务代码只依赖 `LLMProvider` 协议，Mock/OpenAI 兼容可插拔，无 key 可离线测试全链路
2. **不让模型算日期**：模型只输出 `preset`（last_7_days），具体日期由代码按今天解析——模型做日期算术必出错
3. **校验即重试**：模型输出过 pydantic 校验，不合格（如词表外 metric）当失败进指数退避重试
4. **多轮靠合并不靠长上下文**：每轮独立抽取再与上一轮 merge——比塞全量历史便宜且稳定
5. **拒答优先**：指标识别不了就澄清反问；查询结果为空就明说"没有查到"——绝不编造

## M3 的六道防线（Text2SQL 核心含金量）

1. **AST 只读校验**（`text2sql/guard.py`）：sqlglot 解析，只放行单条 SELECT；DML/DDL/PRAGMA/多语句拼接全拦截
2. **表白名单**：模型幻觉出 `sqlite_master`、`secrets` 等表直接拒绝（含子查询/CTE 里的表）
3. **强制 LIMIT**：缺失注入 200，超限钳制——防全表扫描
4. **结构化防注入**：模型只写 `:start/:end/:line` 占位符，参数值由代码从已解析意图注入，模型永远摸不到值
5. **自纠错循环**（上限 2 轮）：guard 拒绝 / 参数缺失 / 执行报错，真实错误信息回灌给模型改写；用尽仍失败 → 降级到 M2 确定性注册表，绝不硬失败
6. **对标测试**：模型 SQL 与手写 service 查询逐日数值一致（`test_text2sql.py::test_generated_sql_matches_handwritten_baseline`）——"怎么证明 Agent 没算错数"的答案

另：**叙述放在管道末段**——LLM 只拿到查询结果（最多 60 行），数字源头唯一，想编也没得编。

## M4 的五个语义层设计（数据治理经验 → Agent 架构）

1. **口径是一等公民**（`semantic/catalog.py`）：每个指标带公式/相关表/维度说明，还有三种生命周期状态——`ambiguous`（口径歧义，反问）、`registered=False`（口径未登记，拒答引导）、`enabled=False`（实现未上线，优雅降级）。口径对错的责任从模型转移到可治理的知识库
2. **混合检索**（`semantic/retrieval.py`）：BM25（词面精确）+ 向量（语义近邻）双路，RRF 融合（只比排名不比分值，天然免疫量纲差异），别名精确命中 rerank 加权。零依赖：BM25 纯 Python（中文 bigram）；**离线 Hash 向量有桶碰撞（"报废率"假相似"废品率"），不参与排序**，只在配了真 Embedding 服务时启用向量一路。向量服务启动探测失败自动降级，运行中途失败则熔断（3 次失败/60 秒冷却）并退回纯 BM25，检索接口不 500
3. **意图词表由知识库驱动**：`metric_vocab_for_prompt(candidates)` 从 catalog 生成——新增指标只改数据，不改 prompt 代码；给候选时只列候选，**"注意"区的指标名也按候选裁剪**（否则召回白做）
4. **schema 按指标路由**：SQL prompt 只供给相关表（问良率不给 WIP 表）——省 token 减干扰；但安全边界不变：guard 仍校验全量表白名单（路由不放松安全，两个层面）
5. **检索的诚实分工**：取数主路径仍按 metric 从 catalog 直取（O(1) 确定性）；检索负责意图候选、SQL 知识注入、知识问答与口径查询 API——检索错了不锁死正确答案（候选非硬闸、知识不压硬规则、出处做集合校验）

## 指标查询接口（M1，Agent 与 HTTP 共用 service 层）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /health | 健康检查 |
| GET | /api/v1/summary | 数据概览 |
| POST | /api/v1/admin/reseed | 重灌模拟数据 |
| GET | /api/v1/metrics/production/daily | 日产量聚合 |
| GET | /api/v1/metrics/quality/yield | 良率口径对比（灵魂接口） |
| GET | /api/v1/metrics/wip | WIP 每日快照 |

## 数据模型里的三颗"雷"（M3/M4 的素材）

1. **返工口径**：`rework_results` 按批次回流。直通率 = qualified/input；含返工良率 = (qualified + requalified)/input
2. **defect_records 不绑批次**：缺陷数与批次合格数不能直接 join
3. **WIP 是快照表**：存量数据不做累计

## 内置数据故事

- L3 组装线**最后 14 天**报废率从 1~3% 劣化到 8~14%（M5 异常预警的目标真异常）
- 固定 seed=42，数据完全可复现——golden set 的地基
- 批次恒等式：qualified + rework + scrap == input

## 目录

```
app/
├── config.py               # 环境配置（数据库 / LLM / 会话 TTL）
├── db.py                   # engine + get_db 事务依赖
├── models.py               # 7 张表
├── seed.py                 # 确定性数据生成器（L3 异常注入）
├── session.py              # 会话存储（内存版 + TTL，接口留给 Redis）
├── schemas.py              # DTO
├── main.py                 # 入口
├── llm/
│   ├── provider.py         # LLMProvider 协议 + OpenAI 兼容 + Mock
│   └── backoff.py          # 指数退避 + 抖动（sleep 可注入）
├── agents/
│   ├── intent.py           # 意图抽取/校验/多轮合并/preset 解析（候选词表由检索驱动）
│   ├── graph.py            # LangGraph 状态机（含知识问答分支，不知道 SSE 存在）
│   ├── knowledge_answer.py # 知识问答：检索证据 -> 带出处回答 -> 出处校验 -> 兜底
│   ├── pipeline.py         # SSE 传输层（节点增量 -> 事件 + 会话维护 + sources）
│   ├── narrator.py         # LLM 叙述（只基于查询结果）+ 模板兜底
│   └── history.py          # 短期记忆 + 摘要压缩
├── services/
│   ├── metrics_service.py  # 指标查询（HTTP 与 Agent 共用）
│   └── anomaly_service.py  # 异常检测（稳健 3σ/基线倍率/环比）
├── semantic/
│   ├── catalog.py          # 指标口径知识库（公式/表/维度/三种状态）
│   ├── bm25.py             # 纯 Python BM25 + 中文 bigram 分词
│   ├── embeddings.py       # Embedding Provider（Hash 离线 / OpenAI 兼容）+ 熔断 + 状态
│   ├── retrieval.py        # 指标检索：BM25+向量 RRF 融合 + 别名 rerank
│   ├── knowledge.py        # 业务知识条目（口径/数据字典/处理规则）
│   ├── knowledge_retrieval.py # 统一检索器：候选召回 / 知识注入 / 证据判定
│   └── schema_route.py     # 按指标路由表子集（prompt 供给）
├── text2sql/
│   ├── schema_desc.py      # 全量 schema（M4 后仅兜底用）
│   ├── guard.py            # sqlglot AST 只读校验 + 表白名单 + 强制 LIMIT
│   ├── executor.py         # 占位符参数注入 + 行数上限 + JSON 序列化
│   └── generator.py        # 口径驱动的 prompt + 自纠错循环
└── routers/
    ├── meta.py             # summary / reseed
    ├── metrics.py          # 薄路由
    ├── semantic.py         # 口径检索/目录 API
    └── ask.py              # POST /ask -> SSE
evals/                      # golden set 32 条（含 2 条知识问答）+ runner + report.md
tests/                      # 133 个用例（含 test_rag_wiring 判别测试）
```

## 可观测（M6）

- 每次 `/ask` 结束前发 `trace` 事件：`{llm_calls, llm_ms, est_tokens, spans[], errors[]}`
- span 结构对齐 OpenTelemetry/Langfuse（name/kind/attributes/duration）——生产上把 `export_jsonl` 换成 Langfuse SDK / OTel exporter，业务代码一行不动（观测点经 `TracedProvider` 装饰器注入，与业务解耦）
- 设 `TRACE_DIR` 环境变量开启 JSONL 落盘（compose 已配好 volume）

## 部署

```bash
docker compose up -d --build            # 无 key 演示模式（Mock）
LLM_API_KEY=sk-xxx docker compose up -d # 真实模型模式
docker compose --profile db up -d       # 带 Postgres
```

## 项目完成状态

六个里程碑 + RAG 接入全部完成并通过验证：**133 个 pytest 用例全绿 + golden set 32/32 + 全链路 curl 实测**（含 SSE 事件流、多轮追问、口径拦截、异常检测、知识问答带出处、trace）。简历叙事定稿见工作区《生产数据Agent_简历定稿.md》。

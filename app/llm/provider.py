"""LLM Provider 抽象层。

设计要点（面试可讲）：
1. 业务代码只依赖 LLMProvider 协议（依赖倒置），不依赖任何厂商 SDK ——
   换 DeepSeek/智谱/本地 vLLM 只是改环境变量
2. MockProvider 保证没有 API key 也能开发/测试全链路 ——
   这是"LLM 应用必须可离线测试"的落地方式
3. 直接用 httpx 调 OpenAI 兼容接口，不引 SDK：协议层（chat/completions）
   裸露在自己代码里，出问题你能修；SDK 黑盒你修不了
4. 模型分级：意图抽取（默认小模型）与 SQL 生成（model 参数指定大模型）
   共用一条通道 —— 成本路由的最小实现
"""

import json
import re
from typing import Protocol

import httpx

from app import config


class LLMError(Exception):
    """LLM 调用失败（网络/超时/解析）。上层决定要不要重试。"""


class LLMProvider(Protocol):
    def chat_json(self, messages: list[dict], *, model: str | None = None) -> dict:
        """对话并要求返回 JSON（结构化输出）。返回解析后的 dict。"""
        ...

    def chat(self, messages: list[dict], *, model: str | None = None) -> str:
        """自由文本对话（叙述生成等）。"""
        ...


class OpenAICompatProvider:
    """OpenAI 兼容 /chat/completions 的最小实现。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 20.0,
        client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._client = client or httpx.Client(timeout=timeout)

    def _post(self, messages: list[dict], model: str | None, json_mode: bool) -> str:
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": 0,
        }
        if json_mode:
            # 各家兼容程度不同，失败了还能靠 prompt 兜底
            payload["response_format"] = {"type": "json_object"}
        try:
            resp = self._client.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        except httpx.HTTPError as exc:
            raise LLMError(f"transport error: {exc}") from exc

        if resp.status_code == 429:
            raise LLMError("rate limited (429)")  # 让上层退避重试
        if resp.status_code >= 400:
            raise LLMError(f"http {resp.status_code}: {resp.text[:200]}")

        try:
            return resp.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, ValueError) as exc:
            raise LLMError(f"unexpected response shape: {exc}") from exc

    def chat_json(self, messages: list[dict], *, model: str | None = None) -> dict:
        return _parse_json(self._post(messages, model, json_mode=True))

    def chat(self, messages: list[dict], *, model: str | None = None) -> str:
        return self._post(messages, model, json_mode=False)


def _parse_json(content: str) -> dict:
    """从模型输出里抠出 JSON：剥掉 ```json 围栏，取最外层花括号。"""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`").lstrip("json").strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LLMError(f"no JSON object in output: {content[:200]}")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"invalid JSON: {exc}") from exc


def build_rule_sql(intent: dict) -> str:
    """Mock 的"理想模型"SQL 生成：按意图拼一条合规 SELECT。

    评测用：golden set 走这条路径测的是管道（口径/校验/执行/对标），
    模型本身的 SQL 准确率要接真实 key 才能评 —— 分层评测的边界。
    """
    metric = intent.get("metric", "")
    line = intent.get("line")
    start, end = intent.get("start"), intent.get("end")
    group_line = intent.get("group_by") == "line"

    if metric == "wip":
        if start and end:
            return (
                "SELECT w.snap_date AS date, l.code AS line, w.wip_qty "
                "FROM wip_snapshots w JOIN lines l ON w.line_id = l.id "
                "WHERE w.snap_date BETWEEN :start AND :end "
                "ORDER BY w.snap_date, l.code"
            )
        return (
            "SELECT w.snap_date AS date, l.code AS line, w.wip_qty "
            "FROM wip_snapshots w JOIN lines l ON w.line_id = l.id "
            "WHERE w.snap_date = (SELECT MAX(snap_date) FROM wip_snapshots) "
            "ORDER BY l.code"
        )

    if metric == "defect_density":
        conds = []
        if start and end:
            conds.append("d.record_date BETWEEN :start AND :end")
        if line:
            conds.append("l.code = :line")
        where = f"WHERE {' AND '.join(conds)} " if conds else ""
        return (
            "SELECT d.record_date AS date, l.code AS line, SUM(d.qty) AS defect_qty, "
            "ROUND(CAST(SUM(d.qty) AS REAL) / MAX(ps.total_input), 6) AS defect_density "
            "FROM defect_records d "
            "JOIN lines l ON d.line_id = l.id "
            "LEFT JOIN (SELECT record_date, SUM(input_qty) AS total_input "
            "FROM production_records GROUP BY record_date) ps "
            "ON ps.record_date = d.record_date "
            f"{where}"
            "GROUP BY d.record_date, l.code ORDER BY d.record_date, l.code"
        )

    cols = {
        "production": "SUM(p.input_qty) AS input_qty, SUM(p.qualified_qty) AS qualified_qty, SUM(p.scrap_qty) AS scrap_qty",
        "fpy": "SUM(p.input_qty) AS input_qty, SUM(p.qualified_qty) AS qualified_qty, "
        "ROUND(CAST(SUM(p.qualified_qty) AS REAL) / SUM(p.input_qty), 4) AS fpy",
        "yield_with_rework": "SUM(p.input_qty) AS input_qty, SUM(p.qualified_qty) AS qualified_qty, "
        "SUM(COALESCE(r.requalified_qty, 0)) AS requalified_qty, "
        "ROUND(CAST(SUM(p.qualified_qty) AS REAL) / SUM(p.input_qty), 4) AS fpy, "
        "ROUND(CAST(SUM(p.qualified_qty) + SUM(COALESCE(r.requalified_qty, 0)) AS REAL) / SUM(p.input_qty), 4) AS yield_with_rework",
        "scrap_rate": "SUM(p.input_qty) AS input_qty, SUM(p.scrap_qty) AS scrap_qty, "
        "ROUND(CAST(SUM(p.scrap_qty) AS REAL) / SUM(p.input_qty), 4) AS scrap_rate",
    }.get(metric)
    if cols is None:
        return ""  # 词表外指标：走管道的自纠错/降级路径

    conds = []
    if start and end:
        conds.append("p.record_date BETWEEN :start AND :end")
    if line:
        conds.append("l.code = :line")
    where = f"WHERE {' AND '.join(conds)} " if conds else ""

    rework_join = (
        "LEFT JOIN (SELECT lot_code, SUM(requalified_qty) AS requalified_qty "
        "FROM rework_results GROUP BY lot_code) r ON r.lot_code = p.lot_code "
        if metric == "yield_with_rework" else ""
    )
    dim = "l.code AS line" if group_line else "p.record_date AS date"
    group = "l.code" if group_line else "p.record_date"
    return (
        f"SELECT {dim}, {cols} "
        "FROM production_records p "
        "JOIN lines l ON p.line_id = l.id "
        f"{rework_join}{where}"
        f"GROUP BY {group} ORDER BY {group}"
    )


class MockProvider:
    """确定性 Mock：意图抽取 / SQL 生成 / 叙述 三类调用都有罐头。

    Mock 的存在证明了一件事：LLM 调用点被隔离到一个边界后面，
    整个管道（编排/校验/自纠错/会话/流式）不依赖网络也能被完整测试。
    """

    # 问题文本 -> 意图 JSON（字段与 app.agents.intent.AskIntent 对齐）
    CANNED: dict[str, dict] = {
        "L3 最近一周的良率": {
            "metric": "yield_with_rework",
            "preset": "last_7_days",
            "line": "L3",
            "group_by": "date",
            "confidence": 0.95,
        },
        "各产线昨天的产量": {
            "metric": "production",
            "preset": "yesterday",
            "group_by": "line",
            "confidence": 0.9,
        },
        "现在的 WIP 是多少": {
            "metric": "wip",
            "group_by": "line",
            "confidence": 0.9,
        },
        "L3 最近有什么异常": {
            "metric": "anomaly",
            "line": "L3",
            "confidence": 0.8,
        },
        # 多轮合并测试用：只有新信息（换分组维度），其余字段留给 merge 继承
        "按产线分呢": {
            "metric": "yield_with_rework",
            "group_by": "line",
            "confidence": 0.85,
        },
        # 显式扩大范围：清除上一轮的产线过滤（all_lines 语义）
        "全部产线的良率": {
            "metric": "yield_with_rework",
            "all_lines": True,
            "confidence": 0.9,
        },
        "各产线呢": {
            "all_lines": True,
            "group_by": "line",
            "confidence": 0.85,
        },
        # 空结果拒答测试用：2020 年的数据必然不存在
        "2020年初的WIP": {
            "metric": "wip",
            "start": "2020-01-01",
            "end": "2020-01-02",
            "confidence": 0.9,
        },
        # M4 口径歧义演示：没说清口径 -> yield（歧义条目，管道反问）
        "上周的合格率怎么样": {
            "metric": "yield",
            "preset": "last_7_days",
            "confidence": 0.7,
        },
        # M4 口径未登记演示：delivery_rate 拒答并引导登记
        "交付达成率怎么样": {
            "metric": "delivery_rate",
            "confidence": 0.75,
        },
        # 知识问答路线：问定义/规则，不是查数据
        "良率怎么算": {"metric": "knowledge", "confidence": 0.95},
        "返工件算不算合格": {"metric": "knowledge", "confidence": 0.95},
        "报废的判定规则是什么": {"metric": "knowledge", "confidence": 0.95},
        "设备稼动率怎么算": {"metric": "knowledge", "confidence": 0.9},
        # ---- M6 golden set 的意图罐头（模拟"理想模型"输出，评测管道本身） ----
        "L3 最近一周的直通率": {"metric": "fpy", "preset": "last_7_days", "line": "L3", "confidence": 0.95},
        "L2 最近一周的产量": {"metric": "production", "preset": "last_7_days", "line": "L2", "confidence": 0.95},
        "L1 最近 30 天的良率": {"metric": "yield_with_rework", "preset": "last_30_days", "line": "L1", "confidence": 0.95},
        "全部产线最近一周的直通率": {"metric": "fpy", "preset": "last_7_days", "confidence": 0.9},
        "今天的产量": {"metric": "production", "preset": "today", "confidence": 0.9},
        "最近一个月的 WIP": {"metric": "wip", "preset": "last_30_days", "confidence": 0.9},
        "L4 昨天的良率": {"metric": "yield_with_rework", "preset": "yesterday", "line": "L4", "confidence": 0.9},
        "上个月各产线的报废率": {"metric": "scrap_rate", "preset": "last_30_days", "group_by": "line", "confidence": 0.9},
        "所有产线的缺陷密度怎么样": {"metric": "defect_density", "confidence": 0.85},
        "昨天 L2 的报废率": {"metric": "scrap_rate", "preset": "yesterday", "line": "L2", "confidence": 0.9},
        "上个月 L3 的直通率": {"metric": "fpy", "preset": "last_30_days", "line": "L3", "confidence": 0.9},
        "最近的在制品情况": {"metric": "wip", "confidence": 0.9},
        "2020 年的产量": {"metric": "production", "start": "2020-01-01", "end": "2020-12-31", "confidence": 0.85},
        "最近一周的良率": {"metric": "yield_with_rework", "preset": "last_7_days", "confidence": 0.9},
        "昨天 L1 的直通率": {"metric": "fpy", "preset": "yesterday", "line": "L1", "confidence": 0.9},
        "L2 最近 30 天的良率": {"metric": "yield_with_rework", "preset": "last_30_days", "line": "L2", "confidence": 0.9},
        "L3 最近 30 天有什么异常": {"metric": "anomaly", "preset": "last_30_days", "line": "L3", "confidence": 0.9},
        "上周的产量怎么样": {"metric": "production", "preset": "last_7_days", "confidence": 0.9},
        "那最近一周呢": {"preset": "last_7_days", "confidence": 0.8},
        "L3 12 月 5 号到 12 月 10 号有什么异常": {
            "metric": "anomaly", "line": "L3", "start": "2026-12-05", "end": "2026-12-10", "confidence": 0.85,
        },
    }

    # 问题文本 -> 罐头 SQL（走完整的 guard 校验 + 参数注入 + 执行，不是直接给结果！）
    CANNED_SQL: dict[str, str] = {
        "L3 最近一周的良率": """
SELECT p.record_date AS date,
       SUM(p.input_qty) AS input_qty,
       SUM(p.qualified_qty) AS qualified_qty,
       SUM(COALESCE(r.requalified_qty, 0)) AS requalified_qty,
       ROUND(CAST(SUM(p.qualified_qty) AS REAL) / SUM(p.input_qty), 4) AS fpy,
       ROUND(CAST(SUM(p.qualified_qty) + SUM(COALESCE(r.requalified_qty, 0)) AS REAL) / SUM(p.input_qty), 4) AS yield_with_rework
FROM production_records p
JOIN lines l ON p.line_id = l.id
LEFT JOIN (SELECT lot_code, SUM(requalified_qty) AS requalified_qty
           FROM rework_results GROUP BY lot_code) r ON r.lot_code = p.lot_code
WHERE l.code = :line AND p.record_date BETWEEN :start AND :end
GROUP BY p.record_date
ORDER BY p.record_date
""",
        "各产线昨天的产量": """
SELECT l.code AS line,
       SUM(p.input_qty) AS input_qty,
       SUM(p.qualified_qty) AS qualified_qty,
       SUM(p.scrap_qty) AS scrap_qty
FROM production_records p
JOIN lines l ON p.line_id = l.id
WHERE p.record_date BETWEEN :start AND :end
GROUP BY l.code
ORDER BY l.code
""",
        "现在的 WIP 是多少": """
SELECT w.snap_date AS date, l.code AS line, w.wip_qty
FROM wip_snapshots w
JOIN lines l ON w.line_id = l.id
WHERE w.snap_date = (SELECT MAX(snap_date) FROM wip_snapshots)
ORDER BY l.code
""",
        "2020年初的WIP": """
SELECT w.snap_date AS date, l.code AS line, w.wip_qty
FROM wip_snapshots w
JOIN lines l ON w.line_id = l.id
WHERE w.snap_date BETWEEN :start AND :end
ORDER BY w.snap_date, l.code
""",
    }

    def __init__(self, canned: dict[str, dict] | None = None):
        self.canned = dict(canned or self.CANNED)
        self.calls: list[list[dict]] = []  # 记录每次调用，测试可断言

    # ---- 路由：按 system prompt 标记区分调用类型 ----
    @staticmethod
    def _system(messages: list[dict]) -> str:
        return next((m["content"] for m in messages if m["role"] == "system"), "")

    @staticmethod
    def _user(messages: list[dict]) -> str:
        return next(
            (m["content"] for m in reversed(messages) if m["role"] == "user"), ""
        )

    def chat_json(self, messages: list[dict], *, model: str | None = None) -> dict:
        self.calls.append(messages)
        system = self._system(messages)
        if "知识问答助手" in system:
            return self._canned_knowledge(system)
        if "SQL 生成器" in system:
            question = self._question_from_user(self._user(messages))
            if question in self.CANNED_SQL:
                return {"sql": self.CANNED_SQL[question]}
            # 罐头未命中：按意图生成规则 SQL（模拟"理想模型"，评测管道本身）
            intent = self._parse_intent(self._user(messages))
            if intent:
                return {"sql": build_rule_sql(intent)}
            return {"sql": ""}
        # 意图抽取：user 内容是问题本身（可能带上下文前缀）
        question = self._user(messages).split("\n")[-1].strip()
        return dict(self.canned.get(question, {"metric": "unknown"}))

    @staticmethod
    def _canned_knowledge(system: str) -> dict:
        """Mock 知识问答：从 prompt 给出的参考资料里取前两条，模拟"据资料作答"。

        出处 id 从 prompt 抽取（不是凭空编），所以主流程的出处集合校验
        在 Mock 下也能正常通过 —— 校验链路本身得到测试覆盖。
        """
        from app.semantic.knowledge import KNOWLEDGE

        cited = [d for d in KNOWLEDGE if f"[{d.id}]" in system][:2]
        if not cited:
            return {"answer": "资料不足以回答这个问题。", "sources": []}
        answer = "【Mock 知识问答】" + "；".join(d.text[:40] for d in cited)
        return {"answer": answer, "sources": [d.id for d in cited]}

    @staticmethod
    def _parse_intent(user: str) -> dict | None:
        m = re.search(r"意图：(\{.*?\})\s*(?:\n|$)", user, flags=re.S)
        if not m:
            return None
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return None

    def chat(self, messages: list[dict], *, model: str | None = None) -> str:
        self.calls.append(messages)
        system = self._system(messages)
        if "对话摘要器" in system:
            return "【Mock 摘要】用户此前询问过生产指标数据（产量/良率/WIP）。"
        m = re.search(r"共 (\d+) 行", self._user(messages))
        n = m.group(1) if m else "若干"
        return f"【Mock 叙述】查询返回 {n} 行数据。接入真实模型后将基于结果生成自然结论。"

    @staticmethod
    def _question_from_user(user: str) -> str:
        # SQL 生成 user 格式: "问题：xxx\n意图：{...}"
        for line in user.split("\n"):
            if line.startswith("问题："):
                return line[3:].strip()
        return user.split("\n")[0].strip()


_provider: LLMProvider | None = None


def get_llm() -> LLMProvider:
    """FastAPI 依赖：按配置返回单例 provider。测试用 dependency_overrides 换成 Mock。"""
    global _provider
    if _provider is not None:
        return _provider
    mode = config.LLM_PROVIDER
    use_mock = mode == "mock" or (mode == "auto" and not config.LLM_API_KEY)
    if use_mock:
        _provider = MockProvider()
    else:
        _provider = OpenAICompatProvider(
            base_url=config.LLM_BASE_URL,
            api_key=config.LLM_API_KEY,
            model=config.LLM_MODEL_INTENT,
            timeout=config.LLM_TIMEOUT_SECONDS,
        )
    return _provider

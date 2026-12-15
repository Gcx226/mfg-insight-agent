"""全局配置。M2 之后 LLM 的 API key、模型分级也集中在这里。

API key 的推荐写法：项目根目录建 `.env` 文件（参考 .env.example），
本模块启动时自动加载（不引入 python-dotenv，10 行解析足够）。
真实环境变量优先级高于 .env —— CI/容器里设 env 即可覆盖。
"""

import os


def _load_dotenv(path: str = ".env") -> None:
    """极简 .env 加载：KEY=VALUE 一行一条，# 注释。已存在的环境变量不覆盖。"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key.strip(), value)


_load_dotenv()

# 默认 SQLite；换 Postgres：DATABASE_URL=postgresql+psycopg://user:pass@host/db
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./mfg_insight.db")

# 数据生成器种子：固定种子 => 完全可复现的数据（回归测试的根基）
DATA_SEED = int(os.getenv("DATA_SEED", "42"))

# 演示数据天数
DATA_DAYS = int(os.getenv("DATA_DAYS", "90"))

# ---------------- LLM 配置（M2） ----------------
# provider 选择：auto = 有 key 用 openai 兼容，没 key 用 mock（离线开发/测试）
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "auto")  # auto | openai | mock
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
# OpenAI 兼容端点。例：
#   DeepSeek: https://api.deepseek.com/v1
#   智谱:     https://open.bigmodel.cn/api/paas/v4
#   阿里:     https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
# 意图抽取用小模型（便宜快）；SQL 生成用大模型（准）—— 模型分级路由
LLM_MODEL_INTENT = os.getenv("LLM_MODEL_INTENT", "deepseek-chat")
LLM_MODEL_SQL = os.getenv("LLM_MODEL_SQL", "deepseek-chat")
# ---------------- 向量检索（embedding）配置 ----------------
# 单独配置，不复用大模型的地址和 key：各家能力不同，
# 例如 DeepSeek 没有 embeddings 接口，智谱、阿里有。
# 只有三项都配置了才调用真实接口；否则用离线词面向量兜底（检索仍可用，但没有语义能力）。
#   智谱: EMBEDDING_BASE_URL=https://open.bigmodel.cn/api/paas/v4  EMBEDDING_MODEL=embedding-3
#   阿里: EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
#         EMBEDDING_MODEL=text-embedding-v3
EMBEDDING_BASE_URL = os.getenv("EMBEDDING_BASE_URL", "")
EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "embedding-3")

# Text2SQL 自纠错上限（执行/校验失败回灌重试的次数）
T2S_MAX_FIX_ROUNDS = int(os.getenv("T2S_MAX_FIX_ROUNDS", "2"))
# SQL 执行行数上限（防大结果集打爆内存/网络）
SQL_MAX_ROWS = int(os.getenv("SQL_MAX_ROWS", "200"))

LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "20"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "3"))
LLM_BACKOFF_BASE_SECONDS = float(os.getenv("LLM_BACKOFF_BASE_SECONDS", "0.5"))

# 会话 TTL：超时未活动的会话被清理
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "1800"))

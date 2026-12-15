"""应用配置（.env 只提供首次启动的默认值）。

§4.9.3：运行时以 settings 表为准，两者冲突时以表为准并在启动日志里说明。
本模块只负责「.env 默认值」这一半，不做任何 DB 访问。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- 默认模型（首次启动用） ---
    default_provider: str = "agnes"
    default_base_url: str = "https://apihub.agnes-ai.com/v1"
    default_model: str = "agnes-2.5-flash"
    default_api_key: str = ""
    default_temperature: float = 0.3
    default_max_tokens: int = 4096

    # --- 辅助模型（Clarify / 分类 / 摘要压缩），留空则全走 primary ---
    fast_model: str = ""
    fast_api_key: str = ""

    # --- 服务 ---
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    database_url: str = "sqlite:///./data/app.db"

    #: 入站访问口令。留空 = 不鉴权（默认，仅本机用）。
    #: 一旦要暴露到局域网/公网，**必须**设置，否则任何人都能发 run、
    #: 甚至把 model.base_url 改成自己的域名来骗走 API Key。
    app_token: str = ""

    #: 同一时刻允许并发跑的 run 数。Guard 只管单个 run 的预算，
    #: 连点 10 次「开始研究」就是 10 条流水线同时打 LLM。
    run_concurrency: int = 2

    #: 出站抓取是否允许私有网段（SSRF 防护开关）。
    #: 默认 False：拒绝 127/10/172.16/192.168/169.254 等地址。
    #: 只有在本机需要抓内网服务时才打开，且清楚它的后果。
    allow_private_networks: bool = False

    # --- GitHub API ---
    # 必须在这里声明：.env 只被 pydantic 读进 Settings，**不会**写进 os.environ，
    # 所以工具层直接 os.environ.get("GITHUB_TOKEN") 永远拿不到值。
    # 匿名配额 60 次/小时，版本演进类问题很容易撞 403。
    github_token: str = ""

    # --- Guard 预算（§10 防跑飞） ---
    max_steps: int = 40
    max_tool_calls: int = 60
    max_rounds: int = 3
    run_timeout_seconds: int = 900

    # --- 编排并发 ---
    #: 同一轮内并发执行的子任务数。子任务间没有真实依赖，
    #: 串行只是历史实现；实测 4 任务串行 250-450s，并发 3 路近似砍半。
    #: 设 1 可退回完全串行（便于复现与限流场景）。
    research_task_concurrency: int = 3

    # --- LLM 网络 ---
    llm_timeout_seconds: float = 120.0
    llm_max_retries: int = 2

    @property
    def data_dir(self) -> Path:
        d = BACKEND_DIR / "data"
        d.mkdir(parents=True, exist_ok=True)
        return d


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

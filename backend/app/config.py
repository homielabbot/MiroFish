"""
配置管理
统一从项目根目录的 .env 文件加载配置
"""

import os
from dotenv import load_dotenv

# 加载项目根目录的 .env 文件
# 路径: MiroFish/.env (相对于 backend/app/config.py)
project_root_env = os.path.join(os.path.dirname(__file__), '../../.env')

if os.path.exists(project_root_env):
    load_dotenv(project_root_env, override=True)
else:
    # 如果根目录没有 .env，尝试加载环境变量（用于生产环境）
    load_dotenv(override=True)


class Config:
    """Flask配置类"""
    
    # Flask配置
    SECRET_KEY = os.environ.get('SECRET_KEY', 'mirofish-secret-key')
    DEBUG = os.environ.get('FLASK_DEBUG', 'True').lower() == 'true'
    
    # JSON配置 - 禁用ASCII转义，让中文直接显示（而不是 \uXXXX 格式）
    JSON_AS_ASCII = False
    
    # ===== LLM / OpenAI 认证配置 =====
    #
    # MiroFish 支持两种认证模式：
    #
    # Mode A — API Key（推荐用于后台/无人值守任务）
    #   LLM_API_KEY:   API 密钥（可来自 OpenAI、阿里云百炼等兼容平台）
    #   LLM_BASE_URL:  API 基础 URL（默认 OpenAI；可改为代理或第三方）
    #   LLM_MODEL_NAME: 模型名称
    #
    # Mode B — OAuth / 用户登录令牌（用于用户交互式调用）
    #   通过 POST /api/auth/openai/credential 存储 OAuth 令牌
    #   完整 OAuth 2.0 PKCE 流程见 docs/openai-oauth.md（待实现）
    #   OPENAI_CLIENT_ID:     OAuth App Client ID（未来 OAuth 流程使用）
    #   OPENAI_CLIENT_SECRET: OAuth App Client Secret（未来 OAuth 流程使用）
    #   OPENAI_REDIRECT_URI:  OAuth 回调 URI（未来 OAuth 流程使用）
    #
    # 注意：ChatGPT 网页登录 ≠ API 配额。两种模式的配额/账单是独立的。
    # 后台报告生成等长时任务必须使用 API Key 模式（Mode A）。
    #
    LLM_API_KEY = os.environ.get('LLM_API_KEY')
    LLM_BASE_URL = os.environ.get('LLM_BASE_URL', 'https://api.openai.com/v1')
    LLM_MODEL_NAME = os.environ.get('LLM_MODEL_NAME', 'gpt-4o-mini')
    # Codex/OpenAI OAuth-backed model default. Keep separate from API-key mode so
    # Codex mode doesn't accidentally inherit a cheap API-key-era model like 4o-mini.
    CODEX_MODEL_NAME = os.environ.get('CODEX_MODEL_NAME', 'gpt-5.4')

    # ===== Modeling Backend Selector =====
    #
    # Controls which backend MiroFish uses for all LLM modeling calls.
    #
    #   api_key  (default)
    #       Uses LLM_API_KEY + LLM_BASE_URL directly.
    #       Stable, production-ready.  Works with any OpenAI-compatible provider.
    #
    #   codex    (partial — see docs/modeling-backend.md)
    #       Routes calls through an OpenAI/Codex OAuth token stored via
    #       POST /api/auth/openai/credential.
    #       Requires the user to log in with their OpenAI account first.
    #       Full OAuth login flow is scaffolded but blocked on OpenAI publishing
    #       a public OAuth App registration.
    #
    MODELING_BACKEND = os.environ.get('MODELING_BACKEND', 'api_key').strip().lower()

    # OAuth 配置（Mode B — 暂未完整实现，用于未来 OAuth 流程）
    OPENAI_CLIENT_ID = os.environ.get('OPENAI_CLIENT_ID')
    OPENAI_CLIENT_SECRET = os.environ.get('OPENAI_CLIENT_SECRET')
    OPENAI_REDIRECT_URI = os.environ.get(
        'OPENAI_REDIRECT_URI', 'http://localhost:5000/api/auth/openai/callback'
    )
    
    # Zep配置
    ZEP_API_KEY = os.environ.get('ZEP_API_KEY')

    # ---- Graph provider selection ----
    # Set GRAPH_PROVIDER=local to use Graphiti + local Neo4j instead of Zep Cloud.
    # Defaults to "zep" for backward-compatibility.
    GRAPH_PROVIDER = os.environ.get('GRAPH_PROVIDER', 'zep').strip().lower()

    # Local Neo4j connection (used when GRAPH_PROVIDER=local)
    NEO4J_URI = os.environ.get('NEO4J_URI', 'bolt://localhost:7687')
    NEO4J_USER = os.environ.get('NEO4J_USER', 'neo4j')
    NEO4J_PASSWORD = os.environ.get('NEO4J_PASSWORD', 'mirofish123')

    
    # 文件上传配置
    MAX_CONTENT_LENGTH = 50 * 1024 * 1024  # 50MB
    UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), '../uploads')
    ALLOWED_EXTENSIONS = {'pdf', 'md', 'txt', 'markdown'}
    
    # 文本处理配置
    DEFAULT_CHUNK_SIZE = 500  # 默认切块大小
    DEFAULT_CHUNK_OVERLAP = 50  # 默认重叠大小
    
    # OASIS模拟配置
    OASIS_DEFAULT_MAX_ROUNDS = int(os.environ.get('OASIS_DEFAULT_MAX_ROUNDS', '10'))
    OASIS_SIMULATION_DATA_DIR = os.path.join(os.path.dirname(__file__), '../uploads/simulations')
    
    # OASIS平台可用动作配置
    OASIS_TWITTER_ACTIONS = [
        'CREATE_POST', 'LIKE_POST', 'REPOST', 'FOLLOW', 'DO_NOTHING', 'QUOTE_POST'
    ]
    OASIS_REDDIT_ACTIONS = [
        'LIKE_POST', 'DISLIKE_POST', 'CREATE_POST', 'CREATE_COMMENT',
        'LIKE_COMMENT', 'DISLIKE_COMMENT', 'SEARCH_POSTS', 'SEARCH_USER',
        'TREND', 'REFRESH', 'DO_NOTHING', 'FOLLOW', 'MUTE'
    ]
    
    # Report Agent配置
    REPORT_AGENT_MAX_TOOL_CALLS = int(os.environ.get('REPORT_AGENT_MAX_TOOL_CALLS', '5'))
    REPORT_AGENT_MAX_REFLECTION_ROUNDS = int(os.environ.get('REPORT_AGENT_MAX_REFLECTION_ROUNDS', '2'))
    REPORT_AGENT_TEMPERATURE = float(os.environ.get('REPORT_AGENT_TEMPERATURE', '0.5'))
    
    @classmethod
    def validate(cls):
        """验证必要配置"""
        errors = []
        if cls.MODELING_BACKEND == 'api_key' and not cls.LLM_API_KEY:
            errors.append(
                "LLM_API_KEY 未配置 (required when MODELING_BACKEND=api_key). "
                "Alternatively set MODELING_BACKEND=codex and provide an OAuth token."
            )
        elif cls.MODELING_BACKEND == 'codex' and not cls.LLM_API_KEY:
            # In codex mode, API key is not required — OAuth token is used instead.
            # We only warn (not error) if neither is configured at startup.
            import logging
            logging.getLogger("mirofish.config").warning(
                "MODELING_BACKEND=codex and LLM_API_KEY is not set. "
                "Ensure an OAuth token has been stored via "
                "POST /api/auth/openai/credential before making LLM calls."
            )
        # Only require ZEP_API_KEY when running in Zep Cloud mode
        if cls.GRAPH_PROVIDER != 'local' and not cls.ZEP_API_KEY:
            errors.append(
                "ZEP_API_KEY 未配置 (set GRAPH_PROVIDER=local to use local Neo4j instead)"
            )
        return errors


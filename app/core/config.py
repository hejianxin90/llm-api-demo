import os
from dotenv import load_dotenv

# 加载项目根目录下的 .env
load_dotenv()

# DeepSeek API 配置
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")

DEEPSEEK_BASE_URL = "https://api.deepseek.com"

DEEPSEEK_MODEL = "deepseek-flash"

# AI 系统提示词
SYSTEM_PROMPT = (
    "你是一名资深云计算和 Kubernetes 架构师，"
    "请使用中文回答。"
)

# 基础配置检查
if not DEEPSEEK_API_KEY:
    raise RuntimeError(
        "未找到 DEEPSEEK_API_KEY，请检查项目根目录下的 .env 文件"
    )

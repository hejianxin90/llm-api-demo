# LLM API Learning

基于 Python、FastAPI 和 DeepSeek API 构建的大语言模型服务项目。

## 1. 项目简介

本项目用于学习和实践大语言模型 API 开发，使用 DeepSeek 提供模型能力，通过 FastAPI 构建 HTTP 服务。

目前已实现：

- DeepSeek API 普通对话
- 多轮会话管理
- SSE 流式对话
- 会话删除
- API 文档与接口测试
- Docker 镜像构建与容器运行

## 2. 技术栈

- Python 3.12
- FastAPI
- Uvicorn
- OpenAI Python SDK
- DeepSeek API
- Pydantic
- python-dotenv
- Docker

## 3. 项目结构

```text
llm-api-demo/
├── app/
│   ├── __init__.py
│   ├── core/
│   │   ├── __init__.py
│   │   └── config.py
│   ├── models/
│   │   ├── __init__.py
│   │   └── chat.py
│   ├── services/
│   │   ├── __init__.py
│   │   └── llm_service.py
│   └── sessions/
│       ├── __init__.py
│       └── manager.py
├── api.py
├── chat.py
├── client.py
├── main.py
├── Dockerfile
├── .dockerignore
├── .gitignore
├── requirements.txt
└── README.md
```

## 4. 环境配置

### 4.1 创建虚拟环境

```powershell
python -m venv .venv
```

### 4.2 激活虚拟环境

```powershell
.\.venv\Scripts\Activate.ps1
```

### 4.3 安装依赖

```powershell
pip install -r requirements.txt
```

### 4.4 配置 API Key

在项目根目录创建 `.env` 文件：

```env
DEEPSEEK_API_KEY=your_api_key
```

请勿将 `.env` 文件提交到 Git 仓库。

## 5. 启动服务

在项目根目录执行：

```powershell
uvicorn api:app --reload --host 0.0.0.0 --port 8000
```

服务启动后：

- API 地址：http://127.0.0.1:8000
- 健康检查：http://127.0.0.1:8000/health
- Swagger API 文档：http://127.0.0.1:8000/docs

## 6. API 接口

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | `/` | 服务欢迎信息 |
| GET | `/health` | 健康检查 |
| POST | `/chat` | 普通对话 |
| POST | `/chat/stream` | SSE 流式对话 |
| DELETE | `/sessions/{session_id}` | 删除会话 |

### 6.1 普通对话

请求示例：

```json
{
  "message": "你好，请介绍一下 Kubernetes。",
  "session_id": null
}
```

### 6.2 多轮对话

首次请求时不传 `session_id`，服务会创建会话并返回 ID。

后续请求使用相同的 `session_id`，即可继续之前的对话。

### 6.3 流式对话

调用：

```text
POST /chat/stream
```

服务通过 Server-Sent Events（SSE）逐步返回模型生成的内容。

## 7. Docker 部署

### 7.1 构建镜像

```powershell
docker build -t llm-api-learning:1.0.0 .
```

### 7.2 启动容器

```powershell
docker run -d --name llm-api -p 8000:8000 --env-file .env llm-api-learning:1.0.0
```

### 7.3 查看容器

```powershell
docker ps
```

### 7.4 查看容器日志

```powershell
docker logs llm-api
```

### 7.5 停止容器

```powershell
docker stop llm-api
```

## 8. 当前项目说明

当前会话历史暂时保存在 Python 内存中。

服务重启后，会话数据会丢失。后续可以使用 Redis 实现持久化会话管理。

## 9. 后续学习方向

- 完善异常处理与日志管理
- 增加自动化测试
- 使用 Redis 管理会话
- 优化 Docker 部署
- 探索 AI Agent 与工具调用
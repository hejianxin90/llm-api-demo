# LLM API Learning

A practical project for learning how to build production-oriented LLM applications with Python, FastAPI, DeepSeek, Redis, Docker, and asynchronous programming.

This project started as a simple LLM API integration and has gradually evolved into a backend service with persistent conversation sessions, streaming responses, distributed locking, error handling, and automated testing.

The goal is to understand not only how to call an LLM API, but also how to build a reliable service around it.

## 1. Features

### LLM Integration
- DeepSeek API integration using the OpenAI-compatible Python SDK.
- Synchronous and asynchronous LLM clients.
- Multi-turn conversations with configurable system prompts.
- Streaming and non-streaming chat completions.

### API Service
- FastAPI-based REST API.
- Server-Sent Events (SSE) for streaming responses.
- Session-based conversation management.
- Request ID middleware for request tracing.
- Global exception handling with safe client-facing error messages.

### Session Management
- Redis-based conversation history persistence.
- Redis List for storing conversation messages.
- Configurable session expiration.
- Sliding TTL refresh when session messages are updated.
- Message trimming to control conversation history size.
- Precise message rollback when an LLM request fails.

### Concurrency and Reliability
- Redis distributed locks for session-level concurrency control.
- Automatic lock renewal during long-running requests.
- Lock ownership checks and safe lock cleanup.
- Fail-closed behavior when lock renewal fails.
- Protection against concurrent requests modifying the same session.
- Cleanup of incomplete streaming responses when clients disconnect.
- Cancellation-safe resource cleanup.

### Logging and Error Handling
- Console and file logging.
- UTF-8 log encoding.
- Rotating log files.
- Configurable log levels.
- Request ID injection into log records.
- Request processing time and execution-stage timing.
- Exception logging with stack traces.
- Sensitive information protection in logs.

### Testing
- Pytest-based unit and integration tests.
- Real Redis integration tests.
- Async API testing with HTTPX.
- Mocking and monkeypatching for failure scenarios.
- Code coverage measurement with pytest-cov.

## 2. Technology Stack

| Category | Technology |
|---|---|
| Language | Python |
| API Framework | FastAPI |
| LLM Provider | DeepSeek |
| LLM SDK | OpenAI Python SDK |
| Data Validation and Settings | Pydantic, pydantic-settings |
| Database / Session Storage | Redis |
| Async Programming | asyncio, AnyIO |
| Streaming | Server-Sent Events (SSE) |
| Containerization | Docker |
| Container Orchestration | Docker Compose |
| Testing | pytest, pytest-asyncio, HTTPX |
| Code Coverage | pytest-cov |
| Version Control | Git |

## 3. Project Structure

```text
llm-api-demo/
├── app/
│   ├── core/
│   │   ├── config.py
│   │   ├── logging_config.py
│   │   ├── redis_client.py
│   │   └── request_context.py
│   ├── models/
│   │   └── chat.py
│   ├── services/
│   │   └── llm_service.py
│   └── sessions/
│       └── manager.py
├── tests/
│   ├── integration/
│   │   ├── test_lock.py
│   │   ├── test_real_redis_lock_renew_failure.py
│   │   ├── test_real_redis_stream_renew_failure.py
│   │   ├── test_redis.py
│   │   ├── test_remove_message.py
│   │   ├── test_session_manager.py
│   │   ├── test_stream_disconnect.py
│   │   ├── test_stream_disconnect_before_first.py
│   │   ├── test_stream_lock.py
│   │   └── test_stream_partial_renew_failure.py
│   ├── unit/
│   ├── conftest.py
│   ├── test_api_basics.py
│   ├── test_chat_rollback.py
│   ├── test_llm_service.py
│   ├── test_lock_renew_failure.py
│   └── test_logging_config.py
├── logs/
├── api.py
├── chat.py
├── client.py
├── main.py
├── compose.yaml
├── Dockerfile
├── pytest.ini
├── requirements.txt
└── README.md
```

## 4. Configuration

The application uses `pydantic-settings` to load configuration from environment variables and the `.env` file.

Create a `.env` file in the project root:

```env
DEEPSEEK_API_KEY=your_deepseek_api_key
DEEPSEEK_MODEL=deepseek-chat
```

The following settings are supported:

| Environment Variable | Description | Default |
|---|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key | Required |
| `DEEPSEEK_BASE_URL` | DeepSeek API endpoint | `https://api.deepseek.com` |
| `DEEPSEEK_MODEL` | DeepSeek model name | Required |
| `REDIS_URL` | Redis connection URL | `redis://redis:6379/0` |
| `SESSION_TTL` | Session expiration time in seconds | `86400` |
| `SYSTEM_PROMPT` | Default system prompt | Application-defined Chinese prompt |

Do not commit your real `.env` file or expose API keys in source code, logs, or public repositories.

### Local Redis Configuration

The default Redis URL uses the Docker Compose service hostname:

```text
redis://redis:6379/0
```

If you run the FastAPI application directly on your local machine while Redis is exposed on localhost, configure:

```env
REDIS_URL=redis://127.0.0.1:6379/0
```

Use the appropriate Redis URL for your execution environment.

## 5. Installation and Local Development

### Prerequisites

- Python 3.12+
- Redis
- Docker and Docker Compose (for containerized deployment)
- A valid DeepSeek API key

### Create a Virtual Environment

```powershell
python -m venv .venv
```

Activate it:

```powershell
.\.venv\Scripts\Activate.ps1
```

### Install Dependencies

```powershell
pip install -r requirements.txt
```

### Start Redis

If using Docker Compose:

```powershell
docker compose up -d redis
```

Check Redis:

```powershell
docker compose exec redis redis-cli PING
```

Expected output:

```text
PONG
```

### Start the API Server

```powershell
uvicorn api:app --reload --host 0.0.0.0 --port 8000
```

The API will be available at:

```text
http://127.0.0.1:8000
```

Interactive API documentation:

```text
http://127.0.0.1:8000/docs
```

## 6. API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| GET | `/` | Root endpoint |
| GET | `/health` | Health check |
| POST | `/chat` | Non-streaming chat completion |
| POST | `/chat/stream` | Streaming chat completion using SSE |
| DELETE | `/sessions/{session_id}` | Delete a conversation session |

### Non-streaming Chat

Endpoint:

```text
POST /chat
```

Example request:

```json
{
  "session_id": "your-session-id",
  "message": "Explain Kubernetes in three sentences."
}
```

The endpoint processes the conversation, calls the LLM asynchronously, and returns the response.

### Streaming Chat

Endpoint:

```text
POST /chat/stream
```

The streaming endpoint uses Server-Sent Events (SSE) to deliver generated content incrementally.

It also handles:
- Client disconnections.
- Model API errors.
- Lock acquisition timeouts.
- Lock renewal failures.
- Incomplete assistant responses.

Errors during streaming are communicated through SSE error events.

### Delete a Session

Endpoint:

```text
DELETE /sessions/{session_id}
```

Deletes the corresponding conversation session.

For exact request and response schemas, refer to the interactive API documentation at `/docs`.

## 7. Docker Deployment

Build and start the application services:

```powershell
docker compose up -d --build
```

Check running containers:

```powershell
docker compose ps
```

View application logs:

```powershell
docker compose logs -f
```

Stop the services:

```powershell
docker compose down
```

The Compose environment provides the Redis service used for persistent conversation storage and distributed locking.

## 8. Session Management and Concurrency Design

Conversation history is stored in Redis rather than Python process memory.

Each session uses a Redis List to maintain its message history.

The session manager provides:
- Session creation and deletion.
- Message insertion and retrieval.
- Message removal and rollback.
- Conversation history trimming.
- Sliding session expiration.

The default session TTL is 24 hours.

### Distributed Locking

Each conversation session has its own Redis lock.

This prevents concurrent requests from modifying the same conversation history at the same time.

The lock implementation includes:
- Configurable lock timeout and acquisition timeout.
- Automatic lock renewal during long-running LLM requests.
- Lock ownership verification.
- Cancellation-safe cleanup.
- Fail-closed behavior when lock renewal fails.

When a lock cannot be safely maintained, the application stops the corresponding operation rather than continuing without concurrency protection.

### Streaming Disconnect Handling

Streaming requests require additional cleanup because clients may disconnect before generation completes.

The application ensures that:
- Incomplete assistant responses are not saved as completed messages.
- Session history is kept consistent.
- Redis locks are released during cleanup.
- Cancellation does not prevent essential cleanup operations.

## 9. Logging and Observability

The application uses Python logging with console and rotating file handlers.

Log files are stored in:

```text
logs/app.log
```

Request ID middleware assigns a request identifier to incoming requests and returns it through the `X-Request-ID` response header.

The logging system records:
- Request identifiers.
- Request processing duration.
- Execution-stage timing.
- Error details and stack traces.
- Application and session-related events.

Sensitive information, such as API keys, should not be written to logs.

## 10. Automated Testing

The project uses pytest for unit and integration testing.

Run all tests:

```powershell
pytest
```

Run unit tests:

```powershell
pytest -m unit
```

Run integration tests:

```powershell
pytest -m integration
```

Integration tests require a reachable Redis instance and valid test configuration.

### Coverage Report

Run tests with coverage:

```powershell
pytest --cov=app --cov=api --cov-report=term-missing
```

Generate an HTML coverage report:

```powershell
pytest --cov=app --cov=api --cov-report=html
```

Open:

```text
htmlcov/index.html
```

### Current Test Status

The project has reached the following test results:

- **63 tests passed**
- **100% code coverage**

The test suite covers API behavior, LLM service logic, session management, Redis operations, distributed locking, lock renewal failures, streaming disconnections, and error rollback.

## 11. Engineering Lessons

This project has been an opportunity to practice several backend engineering concepts:

1. Integrating external LLM APIs into Python applications.
2. Building asynchronous REST APIs with FastAPI.
3. Managing multi-turn conversation state with Redis.
4. Implementing distributed locks for concurrent requests.
5. Handling lock renewal and failure scenarios.
6. Managing cancellation and cleanup in asynchronous streaming workflows.
7. Designing safe exception handling and message rollback.
8. Implementing structured application logging and request tracing.
9. Writing unit and integration tests for failure scenarios.
10. Measuring code coverage and improving test quality.

## 12. Roadmap

Potential next improvements include:

- GitHub Actions CI pipeline.
- API authentication and authorization.
- Rate limiting and request quotas.
- Better metrics and observability.
- Structured logging and distributed tracing.
- LLM request and token usage monitoring.
- Conversation summarization and context-window management.
- Deployment to a cloud environment.
- LLM evaluation and response quality testing.

## Disclaimer

This repository is a hands-on learning project focused on backend engineering for LLM applications.

Although it includes several reliability and concurrency mechanisms, it should not be considered a fully production-hardened service without additional security reviews, load testing, monitoring, and deployment validation.
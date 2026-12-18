
# 使用轻量级 Python 运行环境
FROM python:3.12-slim

# 设置容器内工作目录
WORKDIR /app

# 先复制依赖清单
COPY requirements.txt .

# 安装 Python 依赖
RUN pip install --no-cache-dir -r requirements.txt

# 复制项目代码
COPY . .

# 声明服务端口
EXPOSE 8000

# 启动 FastAPI 服务
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]

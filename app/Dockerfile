FROM python:3.11-slim

# 安装时区数据，让 TZ 环境变量生效（定时提醒按本地时间触发）
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# 以非 root 用户运行，降低容器被攻破后的影响
RUN useradd --create-home --uid 1000 appuser
USER appuser

# Expose Streamlit port
EXPOSE 8501

# 默认启动 dashboard；bot 和 scheduler 在 docker-compose.yml 中各自指定 command
CMD ["streamlit", "run", "dashboard.py", "--server.port", "8501", "--server.address", "0.0.0.0"]

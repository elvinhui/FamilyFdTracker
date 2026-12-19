FROM python:3.11-slim

WORKDIR /app

# Install tzdata for accurate Asia/Kuala_Lumpur scheduling & logging
RUN apt-get update && \
    apt-get install -y --no-install-recommends tzdata && \
    rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

ENV PYTHONUNBUFFERED=1
ENV TZ=Asia/Kuala_Lumpur

# Default command (overridden per service in docker-compose.yml)
CMD ["streamlit", "run", "dashboard.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]

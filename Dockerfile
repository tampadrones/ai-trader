FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml requirements.txt ./
RUN pip install --no-cache-dir numpy pandas scipy backtrader pyyaml requests yfinance statsmodels matplotlib pydantic sqlmodel fastmcp
COPY . .
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
CMD ["python", "-m", "http.server", "8080"]

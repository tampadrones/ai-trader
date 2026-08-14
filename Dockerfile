FROM python:3.11-slim
WORKDIR /app
COPY requirements-research.txt ./
RUN pip install --no-cache-dir -r requirements-research.txt
COPY . .
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
CMD ["python", "-m", "http.server", "8080"]

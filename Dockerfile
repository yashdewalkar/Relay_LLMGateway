FROM python:3.12-slim
WORKDIR /app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-tracing.txt
COPY app ./app
COPY config/demo.json ./config/demo.json
RUN useradd --create-home --uid 10001 gateway
USER gateway
EXPOSE 8000
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]

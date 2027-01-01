# Container for the prediction service (not built in this project: the service is run and load-tested in
# Colab). The same image would run on Cloud Run, which adds autoscaling and load balancing across instances.
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
# The model is not baked into the image: each instance reads the current champion from the model store,
# so promoting or rolling back a model needs no new image.
ENV MODEL_STORE=gs://YOUR_BUCKET/models/serving \
    POLL_SECONDS=60 \
    WEB_CONCURRENCY=1
EXPOSE 8080
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --workers ${WEB_CONCURRENCY}"]

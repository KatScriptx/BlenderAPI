FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    libx11-6 libxi6 libxrender1 libxfixes3 libxxf86vm1 libxkbcommon0 libsm6 libgl1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "bpy==4.5.*"
WORKDIR /app
COPY app.py .
CMD ["python", "app.py"]

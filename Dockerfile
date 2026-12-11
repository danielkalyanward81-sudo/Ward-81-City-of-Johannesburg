FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV DATABASE_PATH=/data/ward81.db UPLOAD_DIR=/data/uploads
CMD ["sh","-c","gunicorn app:app --workers 1 --threads 8 --bind 0.0.0.0:${PORT:-8000}"]

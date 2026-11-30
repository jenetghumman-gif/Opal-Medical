FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[api,dicom]" \
    && useradd --system --uid 10001 medconductor \
    && install -d -o medconductor /data

ENV CUSTODY_DATA_DIR=/data
USER medconductor
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "custody.api:app", "--host", "0.0.0.0", "--port", "8000"]

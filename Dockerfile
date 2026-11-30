FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[api,dicom]" \
    && useradd --system --uid 10001 opal \
    && install -d -o opal /data

ENV CUSTODY_DATA_DIR=/data
USER opal
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "custody.api:app", "--host", "0.0.0.0", "--port", "8000"]

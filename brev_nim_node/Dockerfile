FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY brev_nim_node/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY btp_guard /app/btp_guard
COPY brev_nim_node /app/brev_nim_node

WORKDIR /app/brev_nim_node
EXPOSE 8090

CMD ["uvicorn", "gateway:app", "--host", "0.0.0.0", "--port", "8090", "--workers", "2"]

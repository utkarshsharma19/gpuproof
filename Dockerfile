# GPUProof: one image with the React frontend and the FastAPI server.
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build -- --outDir /web/dist

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GPUPROOF_NO_DOTENV=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gpuproof/ gpuproof/
COPY nettest/ nettest/
COPY notebooks/ notebooks/
COPY scripts/ scripts/
COPY --from=web /web/dist web/dist
# Synthetic demo fleet and its offline reports are deterministic, so they are built into the image.
RUN python -m gpuproof.cli generate -n 2000 >/dev/null && python -m gpuproof.cli scan --mock --workers 8 >/dev/null
RUN useradd -r -u 10001 app && chown -R app /app
USER app
EXPOSE 8000
CMD ["sh", "-c", "uvicorn gpuproof.server:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]

FROM node:22-alpine AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY --from=frontend /build/dist ./app/static
COPY run.sh /run-event-inbox.sh
RUN chmod +x /run-event-inbox.sh
EXPOSE 8098 8099 8100
ENTRYPOINT ["/run-event-inbox.sh"]

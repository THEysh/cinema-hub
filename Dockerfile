# Multi-stage production image for Cinema Hub (finder + React frontend)
FROM node:22-alpine AS web-builder
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-alpine
WORKDIR /app

COPY tools/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY tools/*.py tools/sw.js /app/
COPY tools/streamerlib /app/streamerlib
COPY tools/static /app/static
COPY --from=web-builder /tools/web-dist /app/web-dist

EXPOSE 8899
CMD ["python", "-u", "server.py"]

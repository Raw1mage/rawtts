FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .

ARG NEXT_PUBLIC_BASE_PATH=/rawtts
ARG NEXT_PUBLIC_UXBR_ENABLED=true
ARG NEXT_PUBLIC_UXBR_ORIGIN=https://cms.thesmart.cc
ARG NEXT_PUBLIC_UXBR_PROJECT=6c7cccb888a0f24a85d8ff7eda46b62d9e7e6f88

ENV NEXT_PUBLIC_BASE_PATH=$NEXT_PUBLIC_BASE_PATH \
    NEXT_PUBLIC_UXBR_ENABLED=$NEXT_PUBLIC_UXBR_ENABLED \
    NEXT_PUBLIC_UXBR_ORIGIN=$NEXT_PUBLIC_UXBR_ORIGIN \
    NEXT_PUBLIC_UXBR_PROJECT=$NEXT_PUBLIC_UXBR_PROJECT \
    NEXT_TELEMETRY_DISABLED=1

RUN npm run build

FROM node:22-alpine AS runner
WORKDIR /app

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static

RUN chown -R node:node /app

USER node

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/rawtts').then(r => { if (!r.ok && r.status !== 308) process.exit(1); }).catch(() => process.exit(1))"]

CMD ["node", "server.js"]

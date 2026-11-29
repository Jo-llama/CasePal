# Build from the repository root: docker build -f apps/intake-web/Dockerfile .
# Rewrites are fixed at build time, so the API URL is a build argument.
FROM node:22-slim AS build
ARG CASEPAL_API_URL=http://api:8000
ENV CASEPAL_API_URL=$CASEPAL_API_URL NEXT_TELEMETRY_DISABLED=1
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
COPY apps/intake-web/package.json apps/intake-web/
RUN pnpm install --frozen-lockfile --filter intake-web...
COPY apps/intake-web apps/intake-web
RUN pnpm --filter intake-web build

FROM node:22-slim
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
WORKDIR /app
COPY --from=build /src/apps/intake-web/.next/standalone ./
COPY --from=build /src/apps/intake-web/.next/static ./apps/intake-web/.next/static
COPY --from=build /src/apps/intake-web/public ./apps/intake-web/public
USER node
EXPOSE 3000
CMD ["node", "apps/intake-web/server.js"]

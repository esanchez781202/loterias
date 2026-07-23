# ── Stage 1: Build Astro ─────────────────────────────────────────────
FROM node:20.17-slim AS build
WORKDIR /app

ENV ASTRO_TELEMETRY_DISABLED=1
ENV DO_NOT_TRACK=1

# Configuración npm con reintentos
COPY .npmrc ./

# Instalar dependencias
COPY package*.json ./
RUN npm cache clean --force \
 && npm install --no-audit --no-fund

# Copiar fuentes (el .dockerignore excluye node_modules y dist)
COPY . .

# Parchear dlv + @astrojs/telemetry DESPUÉS del COPY
# para que nada pueda sobreescribir los archivos reparados
RUN node fix-dlv.cjs

# Compilar
RUN npm run build

# ── Stage 2: Serve con Nginx ──────────────────────────────────────────
FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80

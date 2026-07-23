# Guía de configuración — Despliegue automático a VPS (152.53.157.98)

Ficheros incluidos:
- `deploy.sh` — sincroniza manualmente desde tu máquina (rsync incremental)
- `.github/workflows/deploy.yml` — workflow de GitHub Actions (ya en su sitio, se dispara con cada push a `main`)
- `.env.production.example` — plantilla de config para la nube
- `.gitignore` (añadir las líneas de la sección 4 si no las tienes)

## 1. Crear usuario y clave SSH dedicados al despliegue

En el VPS (como root o con sudo):

```bash
adduser deploy
usermod -aG sudo deploy        # solo si necesita reiniciar servicios
mkdir -p /opt/loterias
chown deploy:deploy /opt/loterias
```

En tu máquina local, genera un par de claves SOLO para el despliegue:

```bash
ssh-keygen -t ed25519 -C "deploy-loterias" -f ~/.ssh/deploy_loterias -N ""
ssh-copy-id -i ~/.ssh/deploy_loterias.pub deploy@152.53.157.98
```

Verifica que funciona:

```bash
ssh -i ~/.ssh/deploy_loterias deploy@152.53.157.98
```

## 2. Despliegue manual (deploy.sh)

```bash
chmod +x deploy.sh
./deploy.sh --dry-run     # revisa qué subiría, sin tocar nada
./deploy.sh                # despliegue real
```

Edita `SSH_USER` en `deploy.sh` si usaste un nombre distinto a `deploy`.

## 3. Despliegue automático (GitHub Actions)

El workflow ya está en `.github/workflows/deploy.yml`. Hace dos cosas en cada push a `main`:
1. Sincroniza el código al VPS por rsync (solo lo nuevo/modificado).
2. Se conecta por SSH y ejecuta `docker compose up -d --build` en `/opt/loterias`, para reconstruir y reiniciar los contenedores con el código nuevo.

Pasos para activarlo:

1. En GitHub: **Settings → Secrets and variables → Actions → New repository secret**, crea:

   | Secret | Valor |
   |---|---|
   | `VPS_HOST` | `152.53.157.98` |
   | `VPS_USER` | `deploy` |
   | `VPS_SSH_KEY` | contenido completo de `~/.ssh/deploy_loterias` (clave **privada**) |
   | `VPS_PORT` | `22` (o el puerto real si lo cambiaste) |

2. Verifica antes en el VPS que el usuario `deploy` puede ejecutar `docker compose` sin `sudo` (o que está en el grupo `docker`):
   ```bash
   sudo usermod -aG docker deploy
   ```
   Si no, el paso de rebuild del workflow fallará por permisos.
3. Haz push a `main` — el workflow sincroniza el código y reinicia los contenedores automáticamente.
4. También puedes lanzarlo a mano desde la pestaña **Actions** (`workflow_dispatch`), útil para forzar un redeploy sin cambiar código.
5. Revisa el resultado en la pestaña **Actions**: el último paso corre `docker compose ps` y su salida queda en el log del job.

## 4. Separar configuración local vs nube

En el VPS, dentro de `/opt/loterias/`, crea el `.env.production` real a partir de la plantilla:

```bash
cp .env.production.example .env.production
nano .env.production   # rellena valores reales de producción
```

El `.gitignore` del repo ya excluye `.env` / `.env.*` y exceptúa los `.example` (`!.env.*.example`), así que `.env.production.example` sí queda versionado.

Así el `.env.production` del servidor nunca se sube al repo ni se sobreescribe con cada despliegue (rsync lo excluye explícitamente).

## 5. Reiniciar los contenedores tras desplegar

- **Vía GitHub Actions**: automático — el workflow ya ejecuta `docker compose up -d --build` tras cada sincronización (ver sección 3).
- **Vía `deploy.sh` (manual)**: descomenta el bloque final del script y ajusta el comando a `docker compose up -d --build` si quieres que también reconstruya los contenedores al desplegar a mano.

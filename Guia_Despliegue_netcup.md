# Guía de despliegue — netcup VPS 500 G12

Stack a desplegar (docker-compose.yml, ya sin pgAdmin): Postgres, API FastAPI, Keycloak, frontend Astro/nginx. 4 contenedores.

## 1. Crear el servidor

1. En netcup.com pide el **VPS 500 G12** (2 vCPU / 4 GB RAM DDR5 ECC / 128 GB NVMe). Elige "0 meses" si prefieres sin permanencia (~€6,99/mes) o 12 meses para el precio reducido (~€5,91/mes).
2. Rellena los datos de facturación con cuidado — netcup verifica la dirección antes de aprobar cuentas nuevas.
3. Netcup te manda por correo dos accesos distintos: el **CCP** (Customer Control Panel, para facturación) y el **SCP** (Server Control Panel, para gestionar el servidor). Antes de que el VPS quede activo hay que pagar la factura desde el CCP; en cuentas nuevas puede haber una verificación de identidad adicional.
4. Una vez pagado, entra al **SCP**. En *SSH Keys* añade tu clave pública (o genera una ahí — no uses contraseña).
5. Ve a *Media → Images*, elige **Ubuntu 24.04**, selecciona la clave SSH que acabas de añadir y lanza la instalación. En unos minutos el VPS queda listo con esa clave ya inyectada.
6. Anota la IP pública que te asigna el SCP.

## 2. Conexión inicial y hardening básico

```bash
ssh root@TU_IP

apt update && apt upgrade -y

# Firewall del propio servidor
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw enable
```

Además, en el **SCP** entra al servidor → *Firewall* → *Configure* para activar el firewall propio de netcup (disponible desde G12) y crea reglas que solo permitan entrada por 22, 80 y 443. Así el resto de puertos (5433 de Postgres, 8180 de Keycloak, 8000 de la API) quedan cerrados al exterior aunque el compose los exponga localmente. netcup recomienda mantener también el `ufw` del propio servidor como segunda capa, tal como arriba.

## 3. Instalar Docker

```bash
curl -fsSL https://get.docker.com | sh
apt install -y docker-compose-plugin
docker --version
docker compose version
```

## 4. Subir el proyecto al servidor

Opción A — si tienes el proyecto en un repo Git:
```bash
cd /opt
git clone <url-de-tu-repo> loterias
```

Opción B — copiar directamente desde tu máquina (ejecútalo en tu PC, no en el servidor):
```bash
scp -r "C:\Users\esanc\Documents\Personal\Ernesto\Claude\Loto\Analisis de loteria" root@TU_IP:/opt/loterias
```

## 5. Secretos en `.env` (ya aplicado en el repo)

`docker-compose.yml` ya no trae contraseñas ni la API key en texto plano — usa `${POSTGRES_PASSWORD}`, `${KEYCLOAK_ADMIN_PASSWORD}` y `${FOOTBALL_DATA_API_KEY}`. Docker Compose las lee automáticamente de un fichero `.env` en la misma carpeta.

En el VPS, crea `/opt/loterias/.env` con los valores reales de producción (usa `.env.example` como plantilla, pero con claves fuertes, no las de desarrollo):
```
POSTGRES_PASSWORD=elige-una-clave-fuerte
KEYCLOAK_ADMIN_PASSWORD=otra-clave-fuerte
FOOTBALL_DATA_API_KEY=a6f84d9bdc384318a159d8ff8deb375a
```

Este `.env` está en `.gitignore` y rsync/GitHub Actions lo excluyen siempre, así que nunca se sube al repo ni se sobreescribe con cada despliegue. Si más adelante añades dominio propio (sección 7), suma también `KC_HOSTNAME=auth.tu-dominio.com` a este mismo fichero y a los `environment:` del bloque `keycloak` en `docker-compose.yml`.

## 6. Levantar los contenedores

```bash
cd /opt/loterias
docker compose up -d --build
docker compose ps
docker compose logs -f api
```
Con esto ya tienes el frontend en el puerto 8080, la API en 8000 y Keycloak en 8180, accesibles solo desde el propio servidor (por el firewall del paso 2).

## 7. Dominio + HTTPS con Caddy (reverse proxy)

Caddy obtiene certificados HTTPS automáticamente y es lo más simple para exponer los tres servicios con subdominios. Instálalo en el mismo servidor (fuera de Docker, más sencillo de mantener):

```bash
apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
apt update && apt install -y caddy
```

Edita `/etc/caddy/Caddyfile`:
```
tu-dominio.com {
    reverse_proxy localhost:8080
}

api.tu-dominio.com {
    reverse_proxy localhost:8000
}

auth.tu-dominio.com {
    reverse_proxy localhost:8180
}
```

Antes de esto, apunta en tu proveedor de DNS los registros A de `tu-dominio.com`, `api.tu-dominio.com` y `auth.tu-dominio.com` a la IP del servidor. Luego:

```bash
systemctl reload caddy
```

**Si no tienes dominio propio**, usa un servicio gratuito tipo sslip.io: cualquier nombre `algo.TU-IP-con-guiones.sslip.io` resuelve automáticamente a esa IP (sin tocar DNS), y Caddy le emite certificado Let's Encrypt igual que a un dominio real. Por ejemplo, con IP `152.53.157.98`, el `Caddyfile` quedaría:
```
app.152-53-157-98.sslip.io {
    reverse_proxy localhost:8080
}

api.152-53-157-98.sslip.io {
    reverse_proxy localhost:8000
}

auth.152-53-157-98.sslip.io {
    reverse_proxy localhost:8180
}
```
Sustituye `152.53.157.98` por la IP real de tu VPS. No hace falta ningún registro DNS, ve directo a `systemctl reload caddy`.

Caddy pedirá y renovará los certificados TLS solo. Con esto la app queda accesible en `https://tu-dominio.com`, la API en `https://api.tu-dominio.com` y Keycloak en `https://auth.tu-dominio.com`.

Recuerda actualizar `KC_HOSTNAME` en el `.env` al dominio real (`auth.tu-dominio.com`, o `auth.TU-IP-con-guiones.sslip.io` si usas la alternativa sin dominio) y volver a levantar Keycloak (`docker compose up -d keycloak`) para que emita tokens con la URL correcta.

## 8. Verificación

```bash
curl -I https://tu-dominio.com
curl -I https://api.tu-dominio.com
docker compose ps          # todos "Up" / "healthy"
docker compose logs api --tail=50
```
Abre `https://tu-dominio.com` en el navegador y prueba el login contra Keycloak.

## 9. Mantenimiento básico

- Backup de la base de datos:
  ```bash
  docker exec loterias_db pg_dump -U loterias loterias > backup_$(date +%F).sql
  ```
  Prográmalo con `cron` y copia los `.sql` fuera del servidor (p. ej. a un servicio de backup externo o almacenamiento en otra nube).
- Actualizar: `docker compose pull && docker compose up -d --build`
- Nota: Keycloak corre en modo `start-dev`, pensado para desarrollo. Funciona para un proyecto personal, pero si el uso crece conviene pasarlo a modo producción (`kc.sh start` con base de datos propia en vez de H2) más adelante.

## 10. Acceso desde redes con puertos bloqueados (p. ej. firewall corporativo)

Si necesitas probar el deploy desde una red que bloquea puertos no estándar (solo deja pasar 80/443 salientes), expón Keycloak por 443 con Caddy (sección 7) en vez de acceder por `IP:8180`. Si no tienes dominio, usa la alternativa con sslip.io de esa misma sección (no requiere comprar nada ni tocar DNS). Accede por `https://auth...` — va por HTTPS en el 443 estándar, que casi ninguna red corporativa bloquea.

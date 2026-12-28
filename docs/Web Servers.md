## Running Web Servers

**Date Created:** 2025-10-12  
**Last Updated:** 2026-12-28  
**Last Reviewed:** 2026-09-20

QuickBBS supports multiple web server options for both development and production deployment. Starting with version 3.5.0, the application is fully ASGI-compatible.

### Installing a Web Server

`gunicorn`, `uvicorn`, `hypercorn`, and `granian` are **optional** Poetry dependencies — a plain `poetry install` installs none of them. Install only the one(s) you plan to run, via Poetry extras:

```bash
poetry install --extras uvicorn      # just Uvicorn
poetry install --extras hypercorn    # just Hypercorn
poetry install --extras granian      # just Granian
poetry install --extras gunicorn     # just Gunicorn

# multiple at once
poetry install --extras "uvicorn hypercorn"

# everything (previous default behavior)
poetry install --extras all-servers
```

The Django development server (`manage.py runserver`/`runserver_plus`) needs no extra install — it ships with Django/django-extensions.

### The `QUICKBBS_SERVER` environment variable

Only a process started with `QUICKBBS_SERVER=1` runs QuickBBS's server start-up work:
the filesystem watchdog that invalidates gallery caches when files change, the SSL
certificate expiry check, and the cache-statistics cleanup. Every `start_*.sh` server
script exports it. When you run `granian`, `gunicorn`, `hypercorn` or `uvicorn` by hand,
as in the commands below, set it first:

```bash
export QUICKBBS_SERVER=1
```

Without it the server still serves pages, but gallery changes made on disk are not
noticed until the next `scan`. `manage.py runserver`/`runserver_plus` do not need it.

Only one of these servers can watch the gallery at a time. A second one serves pages and
tries to take over every 5 minutes. After 30 minutes without a watcher it logs
`WatcherTimeout` and stops itself. `WATCHER_RETRY_INTERVAL` and `WATCHER_STARTUP_TIMEOUT`
in `quickbbs/quickbbs_settings.py` set these times.

### Default address and port

`SERVER_IP` and `SERVER_PORT` in `quickbbs/quickbbs_settings.py` set the default address
for `manage.py runserver`, `manage.py runserver_plus` and every `start_*.sh` server script.
An address on the command line replaces them, as a port or as `address:port`:

```bash
python manage.py runserver                  # SERVER_IP:SERVER_PORT
python manage.py runserver 127.0.0.1:9000
./start_granian_http2.sh                    # SERVER_IP:SERVER_PORT
./start_granian_http2.sh 9000               # SERVER_IP, port 9000
```

`runserver_plus` given only a port binds to `127.0.0.1`, which django-extensions fixes in
its own code; give it `address:port` to accept other machines.

`granian`, `gunicorn`, `hypercorn` and `uvicorn` run by hand do not read these settings;
give them an address, as the commands below do.

### Django Development Server (Development Only)

**Basic HTTP:**
```bash
cd quickbbs
python manage.py runserver 0.0.0.0:8888
```

**HTTPS (requires Django Extensions):**
```bash
# Install django-extensions (already in dependencies)
python manage.py runserver_plus --cert-file cert.pem 0.0.0.0:8888
```

**Quick Start (HTTPS, HTTP/1.1 only):**
```bash
cd quickbbs
./start_django_http1.sh
```
Wraps `runserver_plus` with certificate paths expected under `../certs/`. See the script header for the `openssl` command to generate self-signed certificates.

**Pros:** Quick setup, auto-reload on code changes
**Cons:** Not for production, single-threaded, limited performance

---

### Gunicorn (WSGI - Production)

Gunicorn is a production-ready WSGI server with excellent stability.

**Install:** `poetry install --extras gunicorn`

**Basic HTTP:**
```bash
cd quickbbs
gunicorn quickbbs.wsgi:application \
    --bind 0.0.0.0:8888 \
    --workers 4 \
    --threads 2 \
    --timeout 60
```

**With Access Logging:**
```bash
gunicorn quickbbs.wsgi:application \
    --bind 0.0.0.0:8888 \
    --workers 4 \
    --threads 2 \
    --timeout 60 \
    --access-logfile - \
    --error-logfile -
```

**HTTPS (Direct):**
```bash
gunicorn quickbbs.wsgi:application \
    --bind 0.0.0.0:8888 \
    --workers 4 \
    --threads 2 \
    --keyfile /path/to/private.key \
    --certfile /path/to/certificate.crt
```

**Recommended Workers:**
- Workers: `(2 × CPU cores) + 1`
- Threads: 2-4 per worker
- For 4 cores: `--workers 9 --threads 2`

**Pros:** Battle-tested, stable, excellent for WSGI
**Cons:** WSGI only (no async views), no HTTP/2 support

---

### Gunicorn + Uvicorn Workers (ASGI - Production)

Gunicorn with Uvicorn workers combines Gunicorn's process management with Uvicorn's ASGI performance and HTTP/2 support.

**Install:** `poetry install --extras "gunicorn uvicorn"`

**Quick Start with HTTP/2 (Recommended):**
```bash
cd quickbbs
./start_gunicorn_http2.sh
```

This script automatically configures Gunicorn + Uvicorn workers with HTTP/2, HTTPS, and optimal settings.

**Manual Configuration:**

**HTTPS with HTTP/2:**
```bash
cd quickbbs
gunicorn quickbbs.asgi:application \
    -k uvicorn.workers.UvicornWorker \
    -w 4 \
    -b 0.0.0.0:8888 \
    --keyfile /path/to/private.key \
    --certfile /path/to/certificate.crt \
    --timeout 120 \
    --access-logfile - \
    --error-logfile -
```

**Recommended Workers:**
- Workers: `2-4 × CPU cores`
- For 4 cores: `-w 8` to `-w 16`
- Higher timeout for large downloads: `--timeout 120`

**Pros:** Production-grade process management, async support, HTTP/2, graceful restarts
**Cons:** Slightly more complex than standalone Uvicorn

---

### Uvicorn (ASGI - Production) ⭐ RECOMMENDED FOR HTTP/1.1

Uvicorn is a lightning-fast ASGI server with async support. **NOTE: Uvicorn does NOT support HTTP/2.** For HTTP/2 support, use Hypercorn instead.

**Install:** `poetry install --extras uvicorn`

**Quick Start (HTTPS, HTTP/1.1 only):**
```bash
cd quickbbs
./start_uvicorn_http2.sh
```
Despite the filename, this script serves HTTP/1.1 only (Uvicorn cannot negotiate HTTP/2) — it expects certificates under `../certs/`. Use `./start_hypercorn_http2.sh` if you need HTTP/2.

**Manual Commands:**

**Basic HTTP:**
```bash
cd quickbbs
uvicorn quickbbs.asgi:application \
    --host 0.0.0.0 \
    --port 8888 \
    --workers 4
```

**With Auto-Reload (Development):**
```bash
uvicorn quickbbs.asgi:application \
    --host 0.0.0.0 \
    --port 8888 \
    --reload
```

**HTTPS (HTTP/1.1 only):**
```bash
uvicorn quickbbs.asgi:application \
    --host 0.0.0.0 \
    --port 8888 \
    --ssl-keyfile /path/to/private.key \
    --ssl-certfile /path/to/certificate.crt \
    --workers 4 \
    --loop uvloop
```

**Note:** Uvicorn only supports HTTP/1.1. For HTTP/2, use Hypercorn (see below).

**HTTPS with CA Bundle:**
```bash
uvicorn quickbbs.asgi:application \
    --host 0.0.0.0 \
    --port 8888 \
    --ssl-keyfile /path/to/private.key \
    --ssl-certfile /path/to/certificate.crt \
    --ssl-ca-certs /path/to/ca-bundle.crt
```

**Production Configuration:**
```bash
uvicorn quickbbs.asgi:application \
    --host 0.0.0.0 \
    --port 8888 \
    --workers 4 \
    --log-level info \
    --access-log \
    --loop uvloop
```

**Recommended Workers:**
- Workers: `2 × CPU cores`
- For 4 cores: `--workers 8`

**Performance Dependencies:**
- ✅ `httptools` - Fast HTTP/1.1 parsing (installed with the `uvicorn` extra)
- ✅ `uvloop` - Fast event loop (always installed; a main dependency, not optional)

**Pros:** Fast, async support, excellent HTTP/1.1 performance, modern
**Cons:** No HTTP/2 support (use Hypercorn for HTTP/2)

---

### Hypercorn (ASGI - Production) ⭐ RECOMMENDED FOR HTTP/2

Hypercorn is an ASGI server with **native HTTP/2 support** via ALPN negotiation, unlike Uvicorn. Hypercorn also has HTTP/3 (QUIC) support as a library capability, but QuickBBS does not configure or test it — `start_hypercorn_http2.sh` only sets up HTTP/2.

**Install:** `poetry install --extras hypercorn`

**Quick Start with HTTP/2 (Recommended):**
```bash
cd quickbbs
./start_hypercorn_http2.sh
```

This script automatically configures Hypercorn with HTTP/2, HTTPS, and optimal settings.

**Manual Commands:**

**Basic HTTP:**
```bash
cd quickbbs
hypercorn quickbbs.asgi:application \
    --bind 0.0.0.0:8888 \
    --workers 4
```

**HTTPS with HTTP/2 (Automatic):**
```bash
hypercorn quickbbs.asgi:application \
    --bind 0.0.0.0:8888 \
    --keyfile /path/to/private.key \
    --certfile /path/to/certificate.crt \
    --workers 4
```

**Note:** HTTP/2 is automatically enabled via ALPN negotiation when HTTPS is configured (--keyfile and --certfile). Clients that support HTTP/2 will negotiate it automatically.

**HTTPS with Advanced Options:**
```bash
hypercorn quickbbs.asgi:application \
    --bind 0.0.0.0:8888 \
    --keyfile /path/to/private.key \
    --certfile /path/to/certificate.crt \
    --ca-certs /path/to/ca-bundle.crt \
    --workers 4 \
    --worker-class asyncio
```

**HTTP/2 Benefits:**
- 10-30% faster concurrent downloads
- Request multiplexing (multiple requests over single connection)
- Header compression (HPACK reduces bandwidth)
- Better performance under load

**Pros:** Native HTTP/2 support, excellent SSL/TLS, modern, HTTP/3 available as an unconfigured library capability
**Cons:** Slightly slower than Uvicorn for HTTP/1.1 (but faster with HTTP/2)

---

### Granian (ASGI - Production, Tested) ⭐ RECOMMENDED

Granian is a Rust-based ASGI/WSGI server with native HTTP/1, HTTP/2 (via ALPN), and multi-process worker management. It is now tested against QuickBBS and supported alongside Hypercorn and Uvicorn.

**Install:** `poetry install --extras granian`

**Quick Start with HTTP/2:**
```bash
cd quickbbs
./start_granian_http2.sh
```

This script checks for SSL certificates under `../certs/` and installed `granian`, then starts the server with HTTP/2 enabled via ALPN.

**Manual Commands:**

**Basic HTTP:**
```bash
cd quickbbs
granian quickbbs.asgi:application \
    --interface asgi \
    --host 0.0.0.0 \
    --port 8888 \
    --workers 4
```

**HTTPS with HTTP/2:**
```bash
granian quickbbs.asgi:application \
    --interface asgi \
    --host 0.0.0.0 \
    --port 8888 \
    --workers 4 \
    --http 2 \
    --ssl-certificate /path/to/certificate.crt \
    --ssl-keyfile /path/to/private.key \
    --access-log
```

**Recommended Workers:**
- Workers: `2-4 × CPU cores`
- For 4 cores: `--workers 8` to `--workers 16`

**Pros:** Rust-based (fast), native HTTP/2 support, multi-process worker management, simple single-binary setup
**Cons:** Newer/smaller ecosystem than Hypercorn or Uvicorn

---

### HTTPS Configuration

#### Generate Self-Signed Certificate (Development)

```bash
# Generate certificate (valid 365 days)
openssl req -x509 -newkey rsa:4096 \
    -keyout key.pem \
    -out cert.pem \
    -days 365 \
    -nodes \
    -subj "/CN=nerv.local"

# Use with any server
uvicorn quickbbs.asgi:application \
    --host 0.0.0.0 \
    --port 8888 \
    --ssl-keyfile key.pem \
    --ssl-certfile cert.pem
```

**Note:** Browsers will show security warnings for self-signed certificates.

#### Using Existing Certificates

If you have certificates from a CA or Let's Encrypt:

```bash
# Standard format
uvicorn quickbbs.asgi:application \
    --ssl-keyfile /etc/letsencrypt/live/yourdomain.com/privkey.pem \
    --ssl-certfile /etc/letsencrypt/live/yourdomain.com/fullchain.pem
```

#### macOS Keychain Certificates

Export from Keychain Access and convert:

```bash
# Export from Keychain Access as .p12
# Then convert to PEM format
openssl pkcs12 -in certificate.p12 -out certificate.pem -nodes
openssl pkcs12 -in certificate.p12 -out key.pem -nocerts -nodes

# Use with server
uvicorn quickbbs.asgi:application \
    --ssl-keyfile key.pem \
    --ssl-certfile certificate.pem
```

---

### Reverse Proxy (Recommended for Production)

For production deployments, use a reverse proxy (nginx/caddy) in front of the application server.

#### Nginx Configuration

```nginx
server {
    listen 443 ssl http2;
    server_name nerv.local;

    ssl_certificate /path/to/certificate.crt;
    ssl_certificate_key /path/to/private.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    # Security headers
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Frame-Options "DENY" always;
    add_header X-Content-Type-Options "nosniff" always;

    location / {
        proxy_pass http://127.0.0.1:8888;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_redirect off;
    }

    location /static/ {
        alias /path/to/quickbbs/static/;
        expires 30d;
        add_header Cache-Control "public, immutable";
    }
}
```

Run application server without SSL (nginx handles it):
```bash
uvicorn quickbbs.asgi:application --host 127.0.0.1 --port 8888 --workers 4
```

#### Caddy Configuration (Auto SSL)

```caddy
nerv.local {
    reverse_proxy localhost:8888

    # Caddy automatically handles SSL via Let's Encrypt!

    encode gzip

    handle /static/* {
        root * /path/to/quickbbs
        file_server
    }
}
```

**Pros:** Automatic SSL, HTTP/2, load balancing, static file serving
**Cons:** Additional component to manage

---

### Django Settings for HTTPS

When using HTTPS, ensure these settings in `settings.py`:

```python
# Already configured in QuickBBS
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# Add this if using reverse proxy
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
```

---

### Performance Comparison

| Server              | Protocol | Async | HTTP/2 | httptools | Best For                    |
|---------------------|----------|-------|--------|-----------|----------------------------|
| Django Dev          | WSGI     | No    | No     | No        | Development only            |
| Gunicorn (WSGI)     | WSGI     | No    | No     | No        | Legacy/stable production    |
| Gunicorn + Uvicorn  | ASGI     | Yes   | No     | Yes       | Fast HTTP/1.1 production    |
| Uvicorn Standalone  | ASGI     | Yes   | No     | Yes       | Fast HTTP/1.1, simple setup |
| Hypercorn           | ASGI     | Yes   | Yes    | No        | HTTP/2 production            |
| Granian             | ASGI     | Yes   | Yes    | No        | HTTP/2 production, tested ⭐ |

**HTTP/2 Performance Impact:** 10-30% faster concurrent downloads (Hypercorn, Granian)

---

### Choosing the Right Server

**Development:**
- Django dev server: Quick testing, auto-reload
- Uvicorn with `--reload`: Async development with hot-reload

**Production (Recommended Order):**

**For HTTP/2 Support:**
1. **Best: Granian with HTTP/2** (`./start_granian_http2.sh`) ⭐
   - Rust-based, tested and supported against QuickBBS
   - Native HTTP/2 support via ALPN
   - 10-30% faster for concurrent downloads
   - Best for modern production deployments
2. **Alternative: Hypercorn with HTTP/2** (`./start_hypercorn_http2.sh`)
   - Native HTTP/2 support via ALPN
   - 10-30% faster for concurrent downloads
   - HTTP/3 available as a library capability, but unconfigured/untested in QuickBBS
   - Good alternative if you prefer a pure-Python server

**For HTTP/1.1 Only:**
1. **Best: Uvicorn Standalone**
   - Simplest setup
   - Fastest HTTP/1.1 performance
   - Good for small-to-large sites
   - Use when HTTP/2 is not required

2. **Alternative: Gunicorn + Uvicorn Workers** (`./start_gunicorn_http2.sh`)
   - Better process management
   - Graceful restarts without downtime
   - HTTP/1.1 only (despite filename)
   - Best for mission-critical production

3. **Legacy: Gunicorn WSGI Mode**
   - No async support
   - No HTTP/2
   - Use only if you need WSGI compatibility

**Current Recommendation:** Use `./start_granian_http2.sh` for best performance with HTTP/2 support. `./start_hypercorn_http2.sh` remains a solid alternative if you prefer a pure-Python server.

---

## Background Task Worker

QuickBBS requires a separate task worker process running alongside the web server. The web server alone is not sufficient for a fully functional installation.

### Why a Task Worker Is Required

The task worker handles work that happens outside the web request cycle:

- **`generate_missing_thumbnails`** — Generates thumbnails for newly discovered files. When a gallery page loads and finds files without thumbnails, it enqueues this task. Without a running worker, no thumbnails will ever be generated.
- **`daily_cleanup_finished_jobs`** — Periodic task that runs at midnight to purge completed task records from the database, preventing unbounded table growth.

### Task Backend

QuickBBS uses **Django's built-in task framework** (introduced in Django 6), with **[django-dbtasks](https://github.com/davidpoblador/django-dbtasks)** as the default backend. The dbtasks backend stores tasks in the existing PostgreSQL database — no separate message broker (Redis, RabbitMQ, etc.) is required.

Any Django-tasks-compatible backend can be substituted by changing the `TASKS` setting in `settings.py`.

### Starting the Task Worker

**Quick Start:**
```bash
cd quickbbs
./start_task_worker.sh
```

This runs 4 concurrent worker threads (configurable via `NUMBER_OF_WORKERS` in the script).

**Manual Command:**
```bash
cd quickbbs
python manage.py taskrunner -w 4
```

**Options:**
- `-w WORKERS` — Number of concurrent worker threads (default: `max(1, cpu_count - 1)`; the script hardcodes 4 via `NUMBER_OF_WORKERS`)
- `--no-periodic` — Disable periodic tasks (e.g., run workers dedicated to on-demand tasks only)
- `--backend BACKEND` — Use a specific task backend (default: `default`)

### Running in the Background

For production, run the task worker as a persistent background process:

```bash
# Run in background, logging this script's own stdout/stderr to file
nohup ./start_task_worker.sh &> logs/task_worker_stdout.log &

# Or with a process manager (recommended for production)
# Add to your systemd service, supervisor config, etc.
```

Task activity itself (dbtasks runner, task start/finish signals, and the task
bodies in `quickbbs/tasks.py` — thumbnail generation, cleanup, vacuum checks)
is logged separately via Django's `LOGGING` config to `logs/task_worker.log`,
with failures also mirrored to `logs/task_worker-errors.log`. The redirect
above only captures the wrapper script's own output (startup banner, or a
traceback before Django logging is configured), so it uses a different
filename to avoid colliding with those.

### Deployment Checklist

A complete QuickBBS deployment requires **two** processes running simultaneously:

- [ ] Web server (`./start_hypercorn_http2.sh` or equivalent)
- [ ] Task worker (`./start_task_worker.sh`)


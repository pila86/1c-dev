# 1c-agent — OpenHands sandbox

Платформа 1С + EDT/`1cedtcli` + Xvfb/VNC + `1c-dev` + **OpenHands agent-server**, UI — **Agent Canvas**.  
Proposal: [autonomous-agent-sandbox.md](../../docs/proposals/autonomous-agent-sandbox.md).

| Образ | Назначение |
|-------|------------|
| `1c-agent-base:8.5.1-edt2026.2` | платформа + EDT + display + 1c-dev |
| `1c-agent-oh:8.5.1-edt2026.2` | base + OpenHands agent-server (`/health` :8000) |

## Запуск

```bash
# 1) дистры (один раз)
mkdir -p distr/onec distr/edt
# положить zip платформы и tarball EDT

# 2) сборка
./docker/agent/build-oh.sh

# 3) конфиг
cp docker/agent/.env.example docker/agent/.env
# обязательное: HASP_SERVER_ADDR, OH_WORKSPACES_ROOT, OH_DEFAULT_PROJECT,
#   OH_AGENT_HOST_DIR, LLM_BASE_URL + LLM_API_KEY, proxy/certs при необходимости
mkdir -p "$OH_WORKSPACES_ROOT"   # клоны: $OH_WORKSPACES_ROOT/<slug>

# 4) стек
docker compose -f docker/agent/compose.yml --env-file docker/agent/.env up -d
```

Открой **http://127.0.0.1:3000/canvas**, выбери **agent profile** = slug проекта, новый чат.

Данные Canvas — `/home/openhands/.openhands` (путь одинаковый на хосте и в контейнере).  
`openhands-init` на каждом `up`: chown data/toolchain; на проектах — **restore owner** `OH_HOST_UID`/`OH_HOST_GID` (чтобы host `git` не ловил dubious ownership), затем **POSIX ACL** `u:10001:rwX` и `u:OH_HOST_UID:rwX` (default+access — агент пишет в ваши файлы, вы читаете файлы агента).  
Conversation entrypoint **не** делает `chown` на `/workspace`.  
Точечно без перезапуска стека: `./docker/agent/scripts/grant-workspace-acl.sh`.  
Сброс:  
`docker run --rm -v /home/openhands/.openhands:/data alpine sh -c 'rm -rf /data/* /data/.[!.]*'`  
и снова `docker compose up -d` (init починит права).

При старте `openhands-bootstrap` пишет в Settings: LLM provider/profile, MCP и **agent profile на каждый проект** под `OH_WORKSPACES_ROOT`.  
Повтор: `docker compose … run --rm openhands-bootstrap`.

## Несколько проектов

```text
OH_WORKSPACES_ROOT/
  erp/          ← git clone
  zup/
  .oh-runtime/  ← per-chat .1c-dev (не коммитить)
    erp/<convid>/
```

| UI | Runtime |
|----|---------|
| Agent profile `erp` | `$OH_WORKSPACES_ROOT/erp` → `/workspace` |
| Agent profile `zup` | `$OH_WORKSPACES_ROOT/zup` → `/workspace` |
| profile `default` | `$OH_WORKSPACES_ROOT/$OH_DEFAULT_PROJECT` |

Параллельные чаты с разными профилями монтируют разные checkout’ы.  
Опционально `OH_PROJECT_SLUGS=erp,zup` — сидить только эти slug’и (иначе все подкаталоги с `.git`).

### Overlay `.1c-dev` на чат

По умолчанию (`OH_1C_DEV_OVERLAY=1`) каждый conversation получает **свой**  
`$OH_WORKSPACES_ROOT/.oh-runtime/<slug>/<convid>` → `/workspace/.1c-dev`  
(сид `project.yaml` / `tools.yaml` из checkout при первом старте; ИБ/publish/debug не шарятся).  
Исходники и git checkout остаются общими между чатами одного профиля.  
Выключить: `OH_1C_DEV_OVERLAY=0` (снова общий `.1c-dev` в checkout).

Для BSL LS в профиле есть reminder: `register_workspace_folder("/workspaces/<slug>")`  
(`bsl-ls` монтирует весь корень RO на `/workspaces`).

## Что в compose, а что нет

```text
compose up
  ├─ openhands (Canvas, host network, docker.sock)
  ├─ bsl-ls / v8std-* / mcp-atlassian   ← sibling MCP
  ├─ openhands-bootstrap               ← сид LLM + MCP + project profiles
  └─ (chat) Canvas → docker run 1c-agent-oh
         ↑
         docker-wrapper: profile → /workspace + mounts/сеть
```

**Чат не описан как service** — его стартует Canvas. Обход isolated workspace:

[`scripts/docker-wrapper.sh`](scripts/docker-wrapper.sh) + [`scripts/resolve-oh-workspace.py`](scripts/resolve-oh-workspace.py):

| Inject | Откуда |
|--------|--------|
| `/workspace` RW | `OH_WORKSPACES_ROOT/<agent-profile>` (из `OH_RUNTIME_LAUNCHED_PROFILE`) |
| `/workspace/.1c-dev` RW | `.oh-runtime/<slug>/<convid>` (`OH_1C_DEV_OVERLAY`, default on) |
| toolchain cache / tools share | `TOOLCHAIN_*` / `TOOLS_SHARE_*` |
| `--network` | `OH_COMPOSE_NETWORK` (DNS → `bsl-ls`, …) |
| entrypoint + scripts | `OH_AGENT_HOST_DIR` (без rebuild образа) |
| `DISPLAY` | `:99` (Xvfb в entrypoint; нужен `1cv8` /CheckModules) |
| `--ulimit memlock=-1` | нужен `publish.up` / ibsrv (иначе mlock → core dump) |
| `--pids-limit 4096` | ibsrv пул потоков × CPU; default 512 → core dump |
| `--shm-size 1g` | Chromium / BrowserToolSet (иначе /dev/shm 64MiB) |
| MCP forwarder env | `MCP_LOCAL_FORWARD=1` |

В conversation `mcp-local-forward.py` слушает `127.0.0.1:1876x` и проксирует на sibling по DNS — те же URL, что в Settings (`http://127.0.0.1:…/mcp`), работают и для Canvas Test, и в чате.

**Plan / child-conversation в Canvas** при `OH_CONVERSATION_RUNTIME=docker` сейчас ломается upstream: *Conversation runtime rejected the request* ([OpenHands#6163](https://github.com/OpenHands/software-agent-sdk/issues/6163)). Ждём фикса; обход — планировать текстом в обычном чате.

Отладка **без** Canvas (всё видно в compose):

```bash
docker compose -f docker/agent/compose.yml --env-file docker/agent/.env \
  --profile debug up -d sandbox-debug
curl -fsS -H "X-Session-API-Key: $(grep SESSION_API_KEY docker/agent/.env | cut -d= -f2-)" \
  http://127.0.0.1:18000/health
# VNC: localhost:5901
```

### VNC conversation (Canvas docker runtime)

`docker-wrapper` публикует `-p 127.0.0.1::5900` (пустой host-port → ephemeral). После **нового** чата:

```bash
docker ps --filter name=agent-server-conversation --format '{{.Names}} {{.Ports}}'
docker port <container> 5900/tcp   # → 127.0.0.1:49153
vncviewer 127.0.0.1:49153
```

Это Xvfb `:99` (`1cv8`/openbox), не headless Chrome из вкладки Browser. Пароль — `VNC_PASSWORD` в env conversation (иначе `-nopw`).

## LLM

В `.env` (не коммитить ключи и корп. хосты):

```bash
LLM_PROVIDER_NAME=local-openai
LLM_PROVIDER=openai
LLM_BASE_URL=https://llm.example.corp/api/v1/
LLM_API_KEY=...
LLM_MODEL=openai/qwen3.8:27b
LLM_PROFILE_NAME=local-qwen
LLM_NATIVE_TOOL_CALLING=true
LLM_SUPPORTS_VISION=true
LLM_REASONING_EFFORT=none
LLM_MAX_INPUT_TOKENS=210000
LLM_MAX_OUTPUT_TOKENS=32000
```

Префикс `openai/` в модели обязателен для LiteLLM.  
`LLM_SUPPORTS_VISION=true` пишет в профиль `capability_overrides.supports_vision` — иначе кастомный id вроде `openai/qwen3.8:27b` считается text-only (LiteLLM не знает модель), и Canvas отвечает «does not support image understanding». После смены профиля — **новый чат**.

`LLM_MAX_INPUT/OUTPUT` — **клиентские** капы. Cognitum для `qwen3.8:27b` (через `HTTP_PROXY`, напр. `:8118`) обычно отдаёт `context_length`/`max_input_tokens=262144` и без `max_output_tokens`; 210k/32k — запас внутри окна. Проверка: `HTTP_PROXY=… curl -fsS -H "Authorization: Bearer $LLM_API_KEY" "$LLM_BASE_URL/models"`.

### Condenser (автоочистка контекста)

`openhands-bootstrap` сидит LLM-summarizing condenser в Settings и agent profiles:

- `max_tokens` = `LLM_MAX_INPUT − reserved` (default `reserved` = `LLM_MAX_OUTPUT` → **178000**)
- `max_size=120`, `keep_first=4` (раньше soft-сжатие по events; в OH нет Kilocode-style prune)

Переопределение: `OH_CONDENSER_MAX_TOKENS`, `OH_CONDENSER_RESERVED_TOKENS`, `OH_CONDENSER_MAX_SIZE`, `OH_CONDENSER_KEEP_FIRST`.  
После смены — bootstrap + **Stop/Restart** уже открытых чатов (или новый чат).

### Правая панель (Files / Browser)

- Ссылки на **файлы** в чате открывают вкладку Files; агент может вызвать `canvas_ui_control` (`navigate_to_file` / `show_preview` / `open_tab`).
- Вкладка **Browser** заполняется только после `browser_navigate` + `browser_get_state`. Обычный HTTP-линк в markdown **сам** URL в панель не подставляет (`canvas_ui_control open_tab=browser` только открывает пустую вкладку).
- В образе `1c-agent-oh` нужен **Google Chrome** (Ubuntu snap-chromium в Docker не работает). Без бинаря agent-server **не регистрирует** `browser_tool_set` → у агента нет `browser_navigate`. После добавления Chrome: `SKIP_BASE=1 ./docker/agent/build-oh.sh` и **новый** чат.
- Canvas часто стартует conversation с `OH_ENABLE_BROWSER=0` — тогда tools нет даже с Chrome. `docker-wrapper` принудительно ставит `OH_ENABLE_BROWSER=1`.
- При `OH_CONVERSATION_RUNTIME=docker` Browser = сеть **контейнера** (`http://127.0.0.1:8314/` внутри conversation — это ibsrv в том же контейнере; OK для publish).

## MCP

| Service | Settings URL | Примечание |
|---------|--------------|------------|
| `bsl-ls` | `http://127.0.0.1:${BSLLS_MCP_PORT}/mcp` (default 18767) | root → `/workspaces` |
| `v8std-mcp` | `http://127.0.0.1:${V8STD_MCP_PORT}/mcp` (default 18766) | + `v8std-site` |
| `mcp-atlassian` | `http://127.0.0.1:${MCP_ATLASSIAN_PORT}/mcp` (default 18768) | Jira/Confluence |
| `1c-dev` | stdio `1c-dev mcp` | внутри conversation; bootstrap сидит `env.DISPLAY=:99` (stdio MCP часто без наследования env) |

UI **Test connection** для stdio часто красный (в Canvas нет бинаря `1c-dev`) — нормально.  
Не добавляй в UI STDIO `uvx mcp-atlassian` — в sandbox нет `uvx`/creds.  
После смены MCP env — **новый чат** (или `openhands-bootstrap` + новый чат), иначе старый stdio-процесс без `DISPLAY`.

Jira: в `.env` `JIRA_*`; hostname часто только через `HTTP_PROXY` — не клади jira.* в `NO_PROXY`.

## Корп. CA и прокси

1. `*.crt`/`*.pem` → `docker/agent/certs/` (+ rebuild) или mount `ORG_CERTS_HOST_DIR`.
2. `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` в `.env` (в `NO_PROXY` — loopback, HASP IP, DNS sibling’ов) — это **runtime** для Canvas и чатов (`docker-wrapper` прокидывает в conversation).

Сборка: `--proxy` / `.env` нужны только для apt/pip во время `docker build` и **не** запекаются в ENV образа:

```bash
./docker/agent/build-oh.sh --proxy http://host:8119   # только сборка (временный порт ок)
./docker/agent/build-oh.sh --direct                   # PyPI/apt напрямую
# runtime чатов → HTTP_PROXY из docker/agent/.env (compose), не из --proxy сборки
```

## Сборка по шагам

```bash
docker build -t 1c-agent-base:8.5.1-edt2026.2 -f docker/agent/Dockerfile.base .
docker build -t 1c-agent-oh:8.5.1-edt2026.2 \
  --build-arg BASE_IMAGE=1c-agent-base:8.5.1-edt2026.2 \
  --build-arg OH_AGENT_SERVER_VERSION=1.64.1 \
  -f docker/agent/Dockerfile.openhands docker/agent
```

## Env (кратко)

| Переменная | Назначение |
|------------|------------|
| `HASP_SERVER_ADDR` | → `nethasp.ini` |
| `OH_WORKSPACES_ROOT` | корень host-checkout’ов |
| `OH_DEFAULT_PROJECT` | slug для profile `default` |
| `OH_PROJECT_SLUGS` | опц. allowlist профилей |
| `OH_HOST_UID` / `OH_HOST_GID` | владелец checkout + ACL на хосте (`id -u` / `id -g`) |
| `OH_1C_DEV_OVERLAY` | `1` (default) — свой `.1c-dev` на чат; `0` — общий из checkout |
| `OH_AGENT_HOST_DIR` | abs path `docker/agent` для bind entrypoint/scripts |
| `OH_COMPOSE_NETWORK` | сеть стека для conversation |
| `LLM_*` | сид provider + profile (210k/32k — клиентские капы) |
| `OH_CONDENSER_*` | сид condenser (`max_tokens` ≈ input−output, `max_size=120`) |
| `MCP_*` / `JIRA_*` | sibling MCP |
| `TOOLCHAIN_CACHE_HOST_DIR` / `TOOLS_SHARE_HOST_DIR` | кэш между чатами |
| `DOCKER_GID` | GID `docker` на хосте |

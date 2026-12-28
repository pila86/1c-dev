# Ревью ветки `docs/autonomous-agent-sandbox-proposal`

**Дата:** 2026-12-24  
**Ветка:** `docs/autonomous-agent-sandbox-proposal` (`430e799`)  
**База сравнения:** `origin/main` (`2c34559`)  
**Remote:** `origin/docs/autonomous-agent-sandbox-proposal` совпадает с локальной веткой  
**PR:** ещё не создан  
**Рабочее дерево:** чистое  

Секреты, токены и ключи в этом файле не приводятся.

Перед открытием PR ветку лучше не публиковать как есть: в `HEAD` и в истории уже есть внутренние адреса, репозиторий `pila86/1c-dev` публичный.

---

## Bugbot

Найдено 9 issues.

| Status | Severity | Location (file:line) | Finding |
|--------|----------|----------------------|---------|
| исправлено | High | `docker/agent/scripts/mcp-local-forward.py:42` | `socket.create_connection(..., timeout=5)` оставляет timeout 5 с на upstream-сокете. `_pipe_one` считает `socket.timeout` обрывом и делает half-close, поэтому долгий MCP/SSE (в т.ч. `tools/list` у mcp-atlassian) рвётся после 5 с простоя. Timeout оставлен только на connect, после соединения сокет блокирующий. |
| исправлено | High | `docker/agent/entrypoint-openhands.sh:62` | Conversation идёт под `OH_HOST_UID`, а `/opt/1cv8/conf` принадлежит uid 10001. Запись `nethasp.ini` даёт `Permission denied`; fallback в `$HOME/.1cv8/conf` не срабатывает, потому что `mkdir -p` уже существующего каталога успешен. Runtime `HASP_SERVER_ADDR` не применяется. Entrypoint проверяет права на запись и при отказе пишет `$HOME/.1cv8/1C/1cv8/conf/nethasp.ini` — этот путь 1С ищет раньше ConfLocation. |
| исправлено | High | `docker/agent/scripts/resolve-oh-workspace.py:141` | Если profile id нет или имя профиля не резолвится, скрипт молча берёт `OH_DEFAULT_PROJECT`. Чат другого slug монтирует чужой checkout. Резолв fail-closed: default только для профиля `default`, иначе ошибка; wrapper больше не подставляет fallback сам. |
| исправлено | High | `docker/agent/scripts/run-bsl-ls.sh:13` | Холодный старт качает jar через `curl`/`wget`, а сервис использует `eclipse-temurin:21-jre-jammy`, где обычно нет ни того ни другого. При пустом `bsl_ls_data` и без jar в `tools_share` sibling `bsl-ls` не поднимается. В `eclipse-temurin:21-jre-jammy` `curl` и `wget` есть; холодный старт на пустом volume скачал jar и поднял MCP. Скрипт сверяет sha256 с pin `catalog/bsl-ls`, при ошибке не оставляет битый файл и не стартует `java`. |
| исправлено | Medium | `docker/agent/scripts/oh-workdir-proxy.py:146` | `_pipe` закрывает оба сокета после 300 с без данных. Через этот прокси идёт WebSocket чата, поэтому долгий простой/ход агента без кадров обрывает conversation. `_pipe` ждёт данные без idle-timeout; тишина больше не считается обрывом. |
| исправлено | Medium | `docker/agent/scripts/ensure-openhands-settings.py:193` | Provider connection с тем же `display_name` и `base_url` считается актуальным без сверки API key. Смена `LLM_API_KEY` в `.env` и повторный bootstrap ключ не обновляют. Bootstrap ищет connection по `display_name` и делает `PATCH` с актуальными `api_key`, `base_url` и `provider` из `.env`; GET ключ не отдаёт, поэтому запись идёт на каждом seed. |
| исправлено | Medium | `docker/agent/scripts/ensure-openhands-settings.py:653` | `upsert_mcp` для `1c-dev` пропускает обновление, если в JSON есть маркер description. Старый seed без `HOME`/`XDG_*` не перезаписывается, хотя `/CheckModules` и кэш toolchain от этого env зависят. Skip сверяет команду и ключи env; при отсутствии `HOME`/`XDG_*`/`DISPLAY` запись пересоздаётся. Canvas в GET скрывает значения env, поэтому при `**********` проверяются имена ключей. |
| исправлено | Medium | `docker/agent/scripts/docker-wrapper.sh:276` | Wrapper не прокидывает `VNC_PASSWORD` (и не гарантирует runtime `HASP_SERVER_ADDR`) в `docker run`. Entrypoint тогда поднимает x11vnc с `-nopw`, даже если пароль задан в `.env` Canvas. Wrapper копирует непустые `VNC_PASSWORD` и `HASP_SERVER_ADDR` из env Canvas в conversation; пустые значения не передаются, пароль в лог не пишется. |
| исправлено | Medium | `docker/agent/scripts/apply-proxy.sh:77` | Скрипт в конце делает `set +e`. `entrypoint.sh` сорсит его при `set -euo pipefail`, после чего ошибки nethasp/display/doctor в base-entrypoint больше не останавливают старт. Убран mid-file `set +e`; при source сохраняются и восстанавливаются флаги caller (`-e`/`-u`/`pipefail`). |

---

## Security Review

Найдено 11 issues.

| Severity | Location (file:line) | Finding |
|----------|----------------------|---------|
| High | `docker/agent/compose.yml:58` | Canvas работает в `network_mode: host` с `docker.sock`. `LOCAL_BACKEND_API_KEY` по умолчанию пустой, `oh up`/`healthcheck` ходят в API без ключа. Любой локальный процесс получает управление Docker. |
| High | `docker/agent/compose.yml:577` | Профиль `debug` публикует agent-server и VNC как `18000:8000` и `5901:5900` на всех интерфейсах. `VNC_PASSWORD` по умолчанию пустой, `SESSION_API_KEY` по умолчанию `dev-local-key`. |
| High | `docker/agent/compose.yml:273` | `mcp-atlassian` без клиентской аутентификации, `ALLOW_GLOBAL_CRED_FALLBACK=true`. Кто достучится до порта MCP, действует в Jira/Confluence от токенов из `.env`. Порт сейчас на `127.0.0.1`, sibling в compose-сети всё равно без auth. |
| Medium | `docker/agent/Dockerfile.openhands:8` | В комментариях закоммичены реальные внутренние адреса proxy и HASP. Они совпадают с локальным `.env` и уже есть на remote. |
| Medium | `docker/agent/scripts/resolve-oh-workspace.py:145` | Slug профиля подставляется в host path без запрета `..`/`/` и без проверки, что путь внутри `OH_WORKSPACES_ROOT`. Исправлено: slug только один сегмент, итоговый path после realpath обязан лежать внутри корня. |
| Medium | `docker/agent/Dockerfile.openhands:107` | В образ зашиты `SSL_VERIFY=False` и `LITELLM_SSL_VERIFY=False`. LLM-трафик с API-ключом не проверяет сертификат. |
| Medium | `docker/agent/entrypoint-openhands.sh:83` | VNC в conversation по умолчанию без пароля. Wrapper публикует порт только на `127.0.0.1`, локальный процесс всё равно видит экран агента. |
| Medium | `docker/agent/compose.yml:54` | Образы `agent-canvas:latest` и `mcp-atlassian:latest` не запинены. Скачивание `agent-server` и BSL LS jar без checksum. |
| Low | `docker/agent/Dockerfile.base:170` | В `conf.cfg` глобально `DisableUnsafeActionProtection=.*` на весь sandbox. |
| Low | `docker/agent/scripts/apply-proxy.sh:112` | Proxy URL пишется в лог целиком; если в URL есть `user:pass`, секрет утечёт в логи. |
| Low | `docker/agent/.dockerignore:1` | `certs/` не исключены из Docker context. CA не ключи, но локальные org-материалы уходят в daemon и слой образа. `.env` исключён. |

---

## Чувствительные данные и remote

Репозиторий публичный. Ветка уже запушена. Открытие PR само по себе новые секреты не загрузит, но уже запушенное станет ещё заметнее.

### Токены и ключи в git не попали

Локальный `docker/agent/.env` содержит живые `LLM_API_KEY`, Jira-токены и `LOCAL_BACKEND_API_KEY`. Файл не tracked, в истории коммитов этих значений нет. То же для `proxy.env`. GitHub secret scanning по репозиторию: 0 alerts.

### В gitignore и не в индексе

- `docker/agent/.env`
- `docker/agent/proxy.env`
- `docker/agent/certs/*.crt`
- `docker/agent/projects/`
- дистрибутивы 1С/EDT в `distr/`

В дереве только `.gitkeep` и `.env.example` / `proxy.env.example` с пустыми ключами и placeholder-адресами.

### Уже на remote: внутренняя информация

| Что | Где сейчас | История ветки |
|-----|------------|---------------|
| Реальный proxy и HASP | `docker/agent/Dockerfile.openhands:8-10` в `HEAD` | с коммита `2abc4b6` |
| Реальный HASP | в текущем `.env.example` уже placeholder | в `.env.example` коммитов `2abc4b6`, `d2f40b4`, `7f463e9` |
| Реальный LLM base URL | в текущем `README.md` уже нет | в `README.md` тех же трёх коммитов |
| Имя внутреннего LLM-шлюза | `INTERNALS.md`, `.env.example` | да |

Jira URL, email, домашние пути `/home/pila86` и содержимое `projects/cib` в tracked-файлах ветки не найдены. `projects/cib` лежит локально и игнорируется; `git add -f` для него делать не следует.

Чтобы внутренние адреса не оставались в публичной истории, одного нового коммита в `HEAD` мало: нужна очистка истории и согласованный force-push. Токены из `.env` по результатам этой проверки ротировать не требуется: в git они не светились.

---

## Что сделать до PR

1. Заменить реальные внутренние адреса в `docker/agent/Dockerfile.openhands` на placeholder.
2. Решить, чистить ли историю уже запушенной ветки (иначе адреса останутся в публичных коммитах).
3. Не коммитить `.env`, `proxy.env`, certs, `projects/`, дистрибутивы.
4. По желанию закрыть high-находки Bugbot и Security Review до открытия PR.

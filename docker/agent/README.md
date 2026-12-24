# 1c-agent — OpenHands для 1С

Локальный стек: платформа 1С, EDT, `1c-dev` и Agent Canvas.
Разработчику достаточно Docker, дистрибутивов и этого репозитория.

Подробности runtime (wrapper, VNC, MCP, condenser): [INTERNALS.md](INTERNALS.md).

## Что нужно

- Docker и доступ к `docker.sock`
- Лицензия 1С: сетевой HASP (`HASP_SERVER_ADDR`)
- LLM с OpenAI-совместимым API
- Дистрибутивы **только локально**, в git не класть:
  - zip / `setup-full` платформы → `distr/onec/`
  - offline tarball EDT → `distr/edt/`

Каталоги `distr/onec` и `distr/edt` уже есть в репозитории пустыми. Архивы платформы и EDT в git не коммитятся.

## Запуск

```bash
# 1) дистры один раз, не коммитить
#    distr/onec/…
#    distr/edt/…

# 2) конфиг и каталоги
./docker/agent/oh init
$EDITOR docker/agent/.env
# обязательно: HASP_SERVER_ADDR, LLM_BASE_URL, LLM_API_KEY, OH_DEFAULT_PROJECT
# при необходимости: HTTP_PROXY / HTTPS_PROXY и сертификаты в docker/agent/certs/

# 3) checkout проекта
#    $OH_WORKSPACES_ROOT/$OH_DEFAULT_PROJECT   ← git clone

# 4) стек (соберёт образ, если его ещё нет)
./docker/agent/oh up
```

Откройте **http://127.0.0.1:3000/canvas**, выберите agent profile = slug проекта, начните новый чат.

Остановить: `./docker/agent/oh down`.  
Пересобрать образы: `./docker/agent/oh build`.

`oh init` подставляет `OH_HOST_UID` / `OH_HOST_GID`, `DOCKER_GID` и абсолютные пути.
`OPENHANDS_DATA_DIR` по умолчанию `/home/openhands/.openhands` — путь должен быть одинаковым на хосте и в контейнере. Если каталог создать нельзя:

```bash
sudo mkdir -p /home/openhands/.openhands
sudo chown "$(id -u):$(id -g)" /home/openhands/.openhands
```

## Несколько проектов

```text
OH_WORKSPACES_ROOT/
  erp/     ← git clone
  zup/
```

Имя agent profile в Canvas совпадает с каталогом. Клон кладите сами: стек репозитории не скачивает.

## Минимальный `.env`

После `oh init` обычно достаточно проверить:

| Переменная | Зачем |
|------------|--------|
| `HASP_SERVER_ADDR` | лицензия 1С |
| `OH_WORKSPACES_ROOT` | корень checkout’ов |
| `OH_DEFAULT_PROJECT` | slug по умолчанию |
| `LLM_BASE_URL` / `LLM_API_KEY` | модель для Canvas |
| `HTTP_PROXY` / `HTTPS_PROXY` | если без прокси нет выхода |

Остальное имеет рабочие значения по умолчанию. Полный список — в [`.env.example`](.env.example) и [INTERNALS.md](INTERNALS.md).

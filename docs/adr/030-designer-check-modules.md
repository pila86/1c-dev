# ADR-030: Designer `/CheckModules` в `1c-dev check`

**Статус:** Accepted  
**Дата:** 2026-10-08  
**Обновлено:** 2026-11-30 — headless DISPLAY/`xvfb-run`; `/F` = каталог IB  
**Ранее:** 2026-10-12 — один проход без platform `-Extension`

## Контекст

`1c-dev check` (ADR-009) вызывает только `ibcmd infobase config check`. На платформе 8.3.25 это **проверка корректности метаданных**, а не синтаксический контроль модулей: заведомо сломанный BSL (`А = ;`, нет `КонецПроцедуры`) проходит ibcmd с rc=0, тогда как `1cv8 DESIGNER /CheckModules -Server` возвращает ошибки с модулем/строкой/колонкой.

PRD §24 разделяет `check.static` (BSL LS) и `check.platform`. Статический анализ не заменяет компилятор платформы. Batch Designer допустим в product API; интерактивный Конфигуратор по-прежнему вне scope (агент не вызывает Designer вручную).

## Решение

### Pipeline

Один проход по default file IB проекта:

```text
ibcmd infobase config check
1cv8 DESIGNER … /CheckModules -Server …
```

Без platform `--extension` / `-Extension`: состав проверки (только основная конфигурация или вместе с расширениями) — ответственность платформы. `1c-dev` не итерирует `extensions[]` и не принимает CLI/MCP-фильтр по расширению.

Оба шага (metadata + modules) обязательны. Diagnostics накапливаются (не fail-fast). Успех = оба шага без ошибок.

### Adapter

`adapters/platform_1cv8/` — subprocess:

```text
1cv8 DESIGNER /F<ib-dir> /DisableStartupDialogs /DisableStartupMessages
  /Out <log> /CheckModules -Server [-ThinClient …]
```

`/F` принимает **каталог** file IB (папка с `1Cv8.1CD`), а не путь к файлу `1Cv8.1CD` — на Linux-сборке 8.5.x путь к файлу даёт «The infobase is not found» / exit 255. Tool всегда передаёт каталог (как ibcmd).

`/Out` → `.1c-dev/runtime/check-modules.out`. Парсинг → structured diagnostics (`object`, `module`, `line`, `column`, `source: "platform"`; если платформа пишет префикс имени расширения в `/Out` — `relatedObject: Extension.<name>`).

Паттерн запуска/timeout — как у YaXUnit (ADR-029). Linux DESIGNER (wxWidgets) требует **любой** `DISPLAY` даже в batch `/CheckModules`: без него процесс мгновенно завершается кодом **255** без записи `/Out`. Headless-обвязка в `default_run`:

1. `ONEC_CHECK_DISPLAY` → `ONEC_DISPLAY` → `DISPLAY` — инъекция в env дочернего процесса;
2. если display не задан и на PATH есть `xvfb-run` — обёртка `xvfb-run -a` (как test/YaXUnit);
3. rc **255** + пустой `/Out` → diagnostic с `suggestion` про DISPLAY/Xvfb/`xvfb-run`.

### Режимы

Default: `-Server`. Override через CLI/MCP `--mode` (repeatable).

### Diagnostics и exit codes

| Ситуация | Code | Exit |
|----------|------|------|
| Нет `ibcmd` | `1CC001` | `ENV_UNAVAILABLE` (3) |
| Нет `1cv8` | `1CC005` | `ENV_UNAVAILABLE` (3) |
| Нет/битый проект | `1CC002` | `PROJECT_ERROR` (2) |
| Нет file IB | `1CC003` | `PROJECT_ERROR` (2) |
| Ошибки metadata и/или modules | `1CC004` | `CHECK_FAILURE` (1) |

Doctor capability `check` требует `ibcmd` **и** `1cv8`.

Payload `steps`: `metadata`, `modules`.

### Граница

- `/CheckConfig` — later.
- Soft-degrade без `1cv8` — отвергнуто (агент иначе пропускает синтаксис).
- Цикл / filter по `extensions[]` через platform `-Extension` — отвергнуто (scope — платформа).
- Проверка всех `configurations[]` — later (только default, как runtime у check).
- `check.static` (BSL LS) — отдельный трек PRD, не часть этого ADR.
- Auto-build перед check — по-прежнему отвергнуто (ADR-009).

## Альтернативы

| Вариант | Плюсы | Минусы | Вердикт |
|---------|-------|--------|---------|
| Только ibcmd (status quo) | Проще | Не ловит синтаксис модулей | Отвергнуто |
| Только `/CheckModules` | Узко | Теряем metadata gate ibcmd | Отвергнуто |
| `/CheckConfig` сразу | Шире проверки | Тяжелее, шумнее; scope | Отложено |
| Modules по флагу / soft без 1cv8 | Совместимость | Агент пропускает шаг | Отвергнуто |
| A + `/CheckModules` (default Server) | Закрывает дыру; предсказуемо | Нужен 1cv8; lock IB | **Принято** |
| Автоцикл / `--extension` + `-Extension` | Явный контроль nested | N× Designer; дублируем платформу | Отвергнуто |

## Последствия

- CLI/MCP `check` меняет контракт: нужен `1cv8`; payload `steps` = `metadata` / `modules`.
- AGENTS / README: check = один платформенный проход metadata + синтаксис модулей; цикл агента — `build → check` (без auto-build).
- Integration-тесты check требуют и ibcmd, и 1cv8.
- Headless/MCP: задать `DISPLAY` (или `ONEC_DISPLAY` / `ONEC_CHECK_DISPLAY`) либо иметь `xvfb-run`; sandbox `docker/agent` прокидывает `DISPLAY=:99` в conversation и в stdio MCP `1c-dev`.

## Связанные решения

- ADR-003, ADR-005, ADR-009 (дополняется), ADR-023, ADR-029
- PRD §24, §35–§36, §52

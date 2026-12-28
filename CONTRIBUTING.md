# Contributing

## Workflow

1. Выбери issue из актуального [milestone](https://github.com/pila86/1c-dev/milestones) (см. [roadmap](docs/roadmap.md)).
2. Создай ветку: `feature/123-short-description` или `fix/123-short-description`.
3. Реализуй изменения; в коммитах указывай `refs #123`.
4. Открой Pull Request с описанием и ссылкой на issue.

## Формат коммитов

```
<type>(<scope>): <subject>

<body>
```

- **type:** `feat`, `fix`, `docs`, `refactor`, `test`, `chore`
- **scope:** `core`, `cli`, `adapter`, `mcp`, `docs`
- **subject:** кратко на русском языке

Пример:

```
feat(core): добавить загрузку 1c.project.yaml

refs #2
```

## Архитектурные решения

Значимые решения фиксируются в [docs/adr/](docs/adr/) по шаблону [000-template.md](docs/adr/000-template.md).

## Toolchain jars

Рекомендуемый путь (ADR-013 / #48, ADR-033) — без ручных скриптов:

```bash
1c-dev toolchain sync
# alias (переходный период): 1c-dev tools sync
```

Кэш: Linux/macOS `~/.cache/1c-dev/tools/`, Windows `%LOCALAPPDATA%\1c-dev\tools\`.
`toolchain clean` **не** удаляет installed external tools (`~/.local/share/1c-dev/tools/`).

Снятие cache / пакета:

```bash
1c-dev toolchain clean --yes
1c-dev uninstall --yes                # cache + uv tool uninstall
```

## External tools (ADR-033 / #172 / #175 / #177)

Описания инструментов: `catalog/<id>/` (`v8std`, `bsl-search`, `bsl-ls`).
Установка ≠ запуск:

```bash
1c-dev tools list                 # available + installed
1c-dev tools install v8std
1c-dev tools install v8std --no-pull  # только файлы из catalog; без сети
1c-dev tools install --all        # все из catalog (последовательно)
1c-dev services list              # managed: catalog; installed → live status
1c-dev services up v8std
1c-dev services up --all          # installed managed; not-installed — skip+warning
1c-dev services down --all
1c-dev services status --all      # live health
1c-dev services restart v8std   # down + up
1c-dev ide configure            # MCP + guidance; unreachable → warning
1c-dev services status v8std
1c-dev doctor

# bsl-ls (shared Streamable HTTP MCP, process+jar, pin 1.1.0-rc.9):
1c-dev tools install bsl-ls
1c-dev services up bsl-ls
# override jar: ONEC_BSLLS_JAR=/path/to.jar

# bsl-search (ES + BM25; HF corpus при install; ~RAM/disk):
1c-dev tools install bsl-search
1c-dev services up bsl-search
# optional later: EMBEDDING_URL / RERANKER_URL в ~/.local/share/1c-dev/tools/bsl-search/.env

# desire-list проекта (не init):
# .1c-dev/tools.yaml → tools: [v8std, bsl-ls, …]
1c-dev tools check
```

State сервисов: `~/.local/share/1c-dev/services/state.json` (labels `managed-by=1c-dev`).
Данные индекса: `~/.local/share/1c-dev/data/bsl-search/`.
PID/лог process tools: `~/.local/share/1c-dev/data/<id>/runtime/`.

Fallback для разработчиков (те же pin’ы):

```bash
# Linux / macOS
./scripts/fetch-xml-gen.sh
./scripts/fetch-md-reader.sh

# Windows
pwsh scripts/fetch-xml-gen.ps1
pwsh scripts/fetch-md-reader.ps1
```

- Единый JDK для полного toolchain: **JDK 25+** (xml-gen собирается с локальным патчем Gradle 9.1; md-sparrow требует 25+). Override jars: `ONEC_XMLGEN_JAR`, `ONEC_MDREADER_JAR`, `ONEC_MDSPARROW_JAR`
- md-reader: pin MDClasses 0.20.0 (сборка при sync на том же JDK 25)
- md-sparrow (M7 / #153, ADR-032 write D): `1c-dev tools sync` кладёт `md-sparrow.jar` в `tools/` (soft, pin 0.6.11); без jar/JDK → diagnostic `1CS008` / `ENV_UNAVAILABLE` на `apply-mutation`
- yaxunit (M5, ADR-029 §7a): `1c-dev tools sync` кладёт `YAxUnit-<pin>.cfe` в `tools/` (soft); override `ONEC_YAXUNIT_CFE=/path/to/YAxUnit.cfe`. В `project.yaml` не объявляется — runner подключается `1c-dev yaxunit ensure` / `test run`
- apache (publish/webinst, #94): Unix — `./scripts/fetch-apache.sh` или `1c-dev tools sync` (gcc, make, `libpcre2-dev`); Windows — prebuilt zip из манифеста; override `ONEC_APACHE_HOME`

## Тесты

- Unit-тесты — для каждого PR с логикой: `poetry run pytest`.
- Integration-тесты (маркер `integration`) — platform 1С / `ibcmd`, jar xml-gen / md-reader; без них — skip с явным сообщением:
- M3-accept (#52): `poetry run pytest tests/test_m3_acceptance.py -m integration` — CF import round-trip → list/get → ide configure → docs (soft) → build/check; без platform/jars — skip.
- M4-accept (#96): `poetry run pytest tests/test_m4_acceptance.py -m integration` — nested `.1c-dev` → ≥2 configurations + extension → build → `ide --ide-root` → doctor → soft templates / publish ibsrv / publish webinst; без `ibcmd`/xml-gen — skip всего теста; без tmplts / `ibsrv` / достаточного `RLIMIT_MEMLOCK` / `wsap24.so`+Apache — soft-skip соответствующих секций.
- M5-accept (#129): `poetry run pytest tests/test_m5_acceptance.py -m integration` — fixture `yaxunit_spike` (test-extension + `configurations[].tests`) → tools sync / наличие `yaxunit.cfe` → build → `test discover` / `list` / `run` (exit 5 на падающих) / `report` / `runOne`; runner через ensure/cache без ручного `extension add YAXUNIT`; без `ibcmd` / `1cv8` / YaXUnit.cfe — skip.
- M6-accept (#144 / #147): `poetry run pytest tests/test_m6_acceptance.py -m integration` — fixture `debug_spike` → `runtime start --debug --bp` / CLI steps / MCP `debug.*` → wait → variables/eval → continue → stop; плюс `test run --debug --bp` → `debug wait` → `test wait` (yaxunit_spike); без `ibcmd` / `1cv8` / `dbgs` / `DISPLAY` (не-Windows) — skip.
- M7 spike (#149): `poetry run pytest tests/test_edt_cli_smoke.py -m integration` — fixture `edt_spike` → `1cedtcli` export/import + collision rc 204; без `1cedtcli` (`ONEC_EDTCLI` / PATH / `/opt/1C/1CE/components`) — skip (`EDTCLI_SKIP_MESSAGE`). Unit: `tests/test_edtcli_discovery.py`.
- M7 doctor (#151): `1c-dev doctor --output json` → tools.`1cedtcli` + capability `edt` (soft gap `1CD019`); JDK 25+ для md-sparrow — soft `1CD020` (не hard-fail XML-CLI). Unit: `tests/test_doctor.py` (`edtcli` / `md_sparrow_jdk`).
- M7 EdtSourceAdapter (#152): `poetry run pytest tests/test_edt_source_adapter.py tests/test_metadata_read_edt.py` — detect/inspect + `metadata list|get|find` на `edt_spike`; без md-reader jar — skip integration-кейсов.
- M7 md-sparrow (#153): `1c-dev tools sync` → soft `md-sparrow.jar`; override `ONEC_MDSPARROW_JAR`; wrapper `adapters.source.mdsparrow.apply_mutation`. Unit: `tests/test_mdsparrow.py`, `tests/test_mdsparrow_toolchain.py`; smoke mutation на `edt_spike` — skip без jar/JDK 25 (`MD_SPARROW_JDK_SKIP_MESSAGE`).
- M7 metadata write EDT (#154): `metadata.create|update|delete` при `source.format: edt` → md-sparrow apply-mutation (path D). Unit: `tests/test_metadata_write_edt.py`; integration create+attr+update+delete на `edt_spike` — skip без jar/JDK 25.
- M7 build/check EDT (#155): `source.format: edt` → `1cedtcli export` в `.1c-dev/export/<config-id>/` → ibcmd; `check` по file IB после build. Unit: `tests/test_edtcli_client.py`, `tests/test_build_edt.py`; integration `tests/test_build_edt.py -m integration` — skip без `1cedtcli` / ibcmd (`EDTCLI_SKIP_MESSAGE` / `PLATFORM_SKIP_MESSAGE`).
- M7 source.convert (#156): `1c-dev source convert --to=edt|xml` → `1cedtcli` import/export + обновление `configurations[].source.format` (path сохраняется; при path `.` — preserve `.1c-dev`/`.git`). Unit: `tests/test_source_convert.py`, `tests/test_edtcli_client.py` (import); integration round-trip на `edt_spike` — skip без `1cedtcli` (`EDTCLI_SKIP_MESSAGE`).
- M7 MCP source.convert (#157): MCP tool `source.convert` — thin wrapper над `core.source.run_convert` (params `to`/`path`/`config_id`/`force`/`platform_version`; payload `ConvertResult.to_payload()`); без `shell.exec`. Unit: `tests/test_mcp.py` (`test_source_convert_mocked`).
- M7 Source Adapter contract (#158): `poetry run pytest tests/test_source_adapter_contract.py` — capability matrix PRD §50 + detect/inspect/validate (unit) + read/create/write/convert (integration) на XML fixture и `edt_spike`; без md-reader / xml-gen / `1cedtcli` / JDK 25 — skip (`MDREADER_SKIP_MESSAGE` / `XMLGEN_SKIP_MESSAGE` / `EDTCLI_SKIP_MESSAGE` / `MD_SPARROW_JDK_SKIP_MESSAGE`). Matrix: `adapters/source/capabilities.py`; adapters: `XmlSourceAdapter` / `EdtSourceAdapter.capabilities()`.
- M7-accept (#159): `poetry run pytest tests/test_m7_acceptance.py -m integration` — fixture `edt_spike` → `source.convert` xml↔edt → `metadata.list|get|create|update` → `build`/`check` → convert обратно; без `1cedtcli` / ibcmd / JDK 25 (md-sparrow) / md-reader — skip (`EDTCLI_SKIP_MESSAGE` / `PLATFORM_SKIP_MESSAGE` / `MD_SPARROW_JDK_SKIP_MESSAGE` / `MDREADER_SKIP_MESSAGE`).
- M7-accept nested (#164): тот же файл — `test_m7_acceptance_nested_extension_edt_test_run` / `…_mixed_config_and_extension_edt_test_run` / `…_extension_add_format_edt_build`; fixture `yaxunit_spike` → `source.convert --extension` → `build` → `test.run` (YAXUNIT через ensure, ADR-029); smoke `extension add --format edt` → `build`; без `1cedtcli` / ibcmd / `1cv8` / YaXUnit.cfe — skip (`EDTCLI_SKIP_MESSAGE` / `PLATFORM_SKIP_MESSAGE` / сообщение про yaxunit.cfe).
- E-accept (трек E / #71): `poetry run pytest tests/test_e_acceptance.py -m integration` — sample CRUD по волнам E0–E8; без platform/jars — skip.
- Publish ibsrv (#89): `poetry run pytest tests/test_publish_integration.py -m integration` — build → `publish.up` → HTTP 200 на url → down; без `ibcmd`/`ibsrv` или при `RLIMIT_MEMLOCK` hard < 16 МиБ — skip.
- Publish webinst (#94): `poetry run pytest tests/test_publish_webinst_integration.py -m integration` — `publish.up` (backend webinst) → url → down; без `wsap24.so` / Apache home (`tools sync` / `ONEC_APACHE_HOME`) — skip. Бинарь `webinst` не обязателен (1c-dev пишет vrd/conf сам).

```bash
poetry run pytest -m integration
```

- OpenCode + LLM (`opencode`): `poetry run pytest -m opencode` — нужен `opencode` в PATH и `LLM_MODEL` (process env или `tests/.env.integration`, шаблон `tests/.env.integration.example`). Для `opencode/*` достаточно модели; для своего openai-compatible endpoint — ещё `LLM_BASE_URL` / `LLM_API_KEY`. Workspace и артефакты — вне репозитория, в `$TMPDIR/1c-dev-opencode-it/runs/` (override: `ONEC_OPENCODE_IT_DIR`). Локальная LLM — **один поток** (helpers берут file-lock). Без настроек, при недоступной модели или недействительном/просроченном токене — skip.

Перед коммитом: `poetry run ruff check .`, `poetry run mypy`, `poetry run pytest`.

## Issues vs документация

- **GitHub Issues** — рабочий backlog (что делать сейчас).
- **[docs/README.md](docs/README.md)** — актуальная пользовательская документация.
- **[docs/roadmap.md](docs/roadmap.md)** — статус и follow-ups; acceptance M1–M7 — в [docs/archive/milestones/](docs/archive/milestones/).
- Не дублируй полный backlog в markdown.

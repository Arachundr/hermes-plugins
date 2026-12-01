# hermes-plugins

Плагины для [Hermes Agent](https://hermes-agent.nousresearch.com/docs), которые я делаю для себя.
Один репозиторий — чтобы на любом другом компьютере поставить плагин одной командой
и потом обновлять его тоже одной командой.

Машиночитаемый список плагинов: [`index.json`](index.json). Инструкция для ИИ-агентов: [`AGENTS.md`](AGENTS.md).

## Установка на другом устройстве

Нужен установленный Hermes и `git`. Дальше в терминале:

```bash
hermes plugins install Arachundr/hermes-plugins#cost-meter --enable
```

Формат `owner/repo#папка` означает: взять из репозитория подпапку с плагином.
Hermes сам клонирует репозиторий, положит плагин в `plugins/` профиля и включит его.

Обновление после моих правок:

```bash
hermes plugins update cost-meter
```

Проверить, что установилось и включено:

```bash
hermes plugins ls | grep cost-meter
hermes plugins doctor cost-meter
```

## Самый простой способ: попросить агента

На новом компьютере ничего не нужно помнить. Достаточно написать своему агенту в Hermes:

> Поставь себе плагин cost-meter из моего репозитория Arachundr/hermes-plugins.

> Посмотри https://github.com/Arachundr/hermes-plugins — какие там плагины, и поставь нужный.

Агент читает `index.json` и `AGENTS.md` в репозитории, сам находит папку плагина,
выполняет `hermes plugins install …` и проверяет, что плагин включился.

## Что лежит в репозитории

| Папка | Плагин | Версия | Что делает |
|---|---|---|---|
| `cost-meter/` | Cost Meter | 2.0.0 | Панель расходов: сколько стоила текущая сессия, её субагенты и недавние сессии OpenCode. Деньги берутся из биллинга OpenRouter, поэтому сама панель токены не тратит. |
| `key-switcher/` | Key Switcher | 1.1.0 | Переключатель ключей OpenRouter в статусбаре: счётчик бесплатных запросов на каждый ключ, добавление и удаление ключей прямо из окна плагина. Ключи хранятся только локально. |

Подробности по каждому плагину — в его собственном `README.md` внутри папки.

## Полезные плагины не отсюда

Эти я не писал, они живут в своих репозиториях — ставятся напрямую от авторов:

| Плагин | Установка | Зачем |
|---|---|---|
| `quota` | `hermes plugins install rarf/hermes-quota-plugin --enable` | Лимиты и остаток бесплатных запросов по провайдерам, команда `/quota` |
| `advanced-delegation` | `hermes plugins install NousResearch/hermes-official-plugins#advanced-delegation --enable` | Маршрутизация субагентов по моделям (fast / standard / strong / vision) |
| `hermes-genui` | `hermes plugins install sagarmainkar/hermes-genui --enable` | Визуальные блоки в чате: дашборды, сравнения, отчёты |

## Требования и оговорки

- Cost Meter читает `state.db` активного профиля Hermes и `opencode.db` (OpenCode CLI).
  Если база OpenCode лежит не в `~/.local/share/opencode/opencode.db`, задайте путь в
  переменной `OPENCODE_DB`.
- Баланс счёта OpenRouter показывается только если в окружении есть ключ OpenRouter.
- Windows и Linux проверялись; на macOS не проверялось.

## Как добавить новый плагин в этот репозиторий

1. Папка плагина копируется в корень репозитория (внутри обязателен `plugin.yaml`).
2. `hermes plugins doctor <папка>` должен пройти без ошибок.
3. Строка добавляется в таблицу выше.
4. Коммит и `git push`.

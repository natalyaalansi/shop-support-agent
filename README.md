# Shop Support Agent

## Подготовка

Нужны Python 3.10+, SQLite с FTS5 и Ollama. Выполняйте команды из корня проекта (macOS/Linux).

Если Ollama ещё не запущена, выполните `ollama serve` в отдельном терминале.

При первом запуске подготовьте окружение и базу данных.

```bash
ollama pull qwen3:14b
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
test -f data/shop.db || sqlite3 data/shop.db < data/shop.sql
```

В новом терминале снова активируйте окружение командой `source .venv/bin/activate`.

## Запуск агента

```bash
python main.py
```

Введите запрос в консоли. Для выхода введите `exit`.

## Запуск Eval

```bash
python -m evaluation.eval --runs 3 --name verification
```

Каждый из 27 сценариев выполняется трижды на временной БД.
Результаты сохраняются в `eval_results/verification.json`.
Чтобы сохранить предыдущий результат, измените значение `--name`.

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

Если агент запросит email, отправьте адрес следующей строкой.
Команда `отмена` очищает контекст чата, `exit` завершает сеанс.

## Запуск Eval

```bash
python -m evaluation.eval --runs 3 --name verification
```

Команда запускает все [36 сценариев](evaluation/eval_cases.py) по три раза.
Для каждого запуска создаётся временная БД. Реплики одного диалога используют общую
сессию, а варианты формулировок проверяются независимо.

Результаты и метрики сохраняются в `eval_results/verification.json`.
Для следующего запуска с сохранением предыдущего результата укажите другое имя в `--name`.

## Быстрые тесты без Ollama

```bash
python -m unittest discover -v
```

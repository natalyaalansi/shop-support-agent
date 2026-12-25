import re
import sqlite3
from pathlib import Path


KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge"

DOCUMENTS = ["rules.md", "courses.md"]

STOP_WORDS = {
    "курс", "курсы", "курсов", "сколько", "какой",
    "какие", "когда", "можно", "что", "как",
    "условия", "получить", "стоит", "для",
}


def search_documents(query, limit=3):
    """Ищет информацию в документах с помощью BM25."""

    # 1. Разбиваем запрос на отдельные слова.
    words = re.findall(r"\w+", query.lower())

    # 2. Убираем короткие и неинформативные слова.
    keywords = []

    for word in words:
        if len(word) >= 3 and word not in STOP_WORDS:
            keywords.append(word)

    if not keywords:
        return []

    # 3. Формируем поисковый запрос.
    search_terms = []

    for word in keywords:
        search_terms.append(f'"{word[:5]}"*')

    search_query = " OR ".join(search_terms)

    # 4. Создаём временную базу данных для поиска.
    with sqlite3.connect(":memory:") as conn:

        conn.row_factory = sqlite3.Row

        conn.execute("""
            CREATE VIRTUAL TABLE documents
            USING fts5(source UNINDEXED, title, content)
        """)

        # 5. Читаем документы и разбиваем их на разделы.
        for filename in DOCUMENTS:

            file_path = KNOWLEDGE_DIR / filename

            text = file_path.read_text(encoding="utf-8")

            sections = re.split(r"(?m)(?=^## )", text)

            for section in sections:

                section = section.strip()

                if not section:
                    continue

                title = section.splitlines()[0].lstrip("# ")

                conn.execute("""
                    INSERT INTO documents (source, title, content)
                    VALUES (?, ?, ?)
                """, (filename, title, section))

        # 6. Ищем наиболее подходящие разделы через BM25.
        rows = conn.execute("""
            SELECT source, title, content
            FROM documents
            WHERE documents MATCH ?
            ORDER BY bm25(documents, 0, 3, 1)
            LIMIT ?
        """, (search_query, limit)).fetchall()

        # 7. Формируем список результатов.
        results = []

        for row in rows:
            results.append(dict(row))

        return results
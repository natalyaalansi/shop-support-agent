import re

from app.dialog import Dialog

try:
    import readline  # noqa: F401  Включает редактирование строки в терминале.
except ImportError:
    pass


def confirm_action(action):
    """Запрашивает подтверждение пользователя."""

    answer = input(f"{action} [да/нет]: ")

    return answer.strip().lower() == "да"


def main():
    """Запускает чат с агентом."""

    print("Shop Support Agent")
    print("Для выхода введите exit, для отмены запроса — отмена.")
    dialog = Dialog()

    while True:
        user_input = input("\nВы: ").strip()
        # Стрелки при вставке строки или при работе без readline.
        user_input = re.sub(r"(?:\x1b|\^\[)\[[ABCD]", "", user_input).strip()

        if user_input.lower() == "exit":
            break
        if not user_input:
            continue
        result = dialog.reply(user_input, confirm=confirm_action)
        print(f"Агент: {result.answer}")


if __name__ == "__main__":
    main()

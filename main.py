from app.agent import run_agent


def confirm_action(action):
    """Запрашивает подтверждение пользователя."""

    answer = input(f"{action} [да/нет]: ")

    return answer.strip().lower() == "да"


def main():
    """Запускает чат с агентом."""

    print("Shop Support Agent")
    print("Для выхода введите exit.")

    while True:

        user_input = input("\nВы: ").strip()

        if user_input.lower() == "exit":
            break

        if not user_input:
            continue

        answer = run_agent(
            user_input,
            confirm=confirm_action,
        )

        print(f"Агент: {answer}")


if __name__ == "__main__":
    main()
def add(left: float, right: float) -> float:
    return left + right


def calculate_from_inputs(left: str, right: str) -> float:
    return add(float(left), float(right))


def main() -> None:
    left = input('First number: ')
    right = input('Second number: ')
    print(calculate_from_inputs(left, right))


if __name__ == '__main__':
    main()

def format_name(first: str, last: str) -> str:
    first = first.strip().title()
    last = last.strip().title()
    return first + ' ' + last

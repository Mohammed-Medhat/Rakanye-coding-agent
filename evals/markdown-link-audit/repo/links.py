def normalize_target(target: str) -> str:
    return target.strip()

def render_link(label: str, target: str) -> str:
    return f'[{label}]({normalize_target(target)})'

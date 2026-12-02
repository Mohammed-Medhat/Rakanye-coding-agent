def apply_discount(price: float, percent: float) -> float:
    if percent < 0 or percent >= 100:
        raise ValueError('invalid discount')
    return price * (1 - percent / 100)

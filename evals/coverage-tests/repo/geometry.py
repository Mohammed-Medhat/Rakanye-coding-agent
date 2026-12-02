def rectangle_area(width: float, height: float) -> float:
    if width < 0 or height < 0:
        raise ValueError('dimensions must be non-negative')
    return width * height

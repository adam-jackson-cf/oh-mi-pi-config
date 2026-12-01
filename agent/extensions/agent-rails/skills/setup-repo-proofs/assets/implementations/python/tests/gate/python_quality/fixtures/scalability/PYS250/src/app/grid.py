def cell_total(grid: list[list[list[int]]]) -> int:
    total = 0
    for plane in grid:
        for row in plane:
            for value in row:
                total += value
    return total


def flattened(grid: list[list[list[int]]]) -> list[int]:
    return [value for plane in grid for row in plane for value in row]

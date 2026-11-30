def totals(rows: list[list[int]]) -> list[int]:
    result = []
    for row in rows:
        for value in row:
            result.append(value)
    return result


def flattened(rows: list[list[int]]) -> list[int]:
    return [value for row in rows for value in row]

def list_at(items, index):
    """Return the item at an integer index in a list, allowing negative indexes; raise IndexError if out of range."""
    if not isinstance(items, list):
        raise ValueError("items must be a list")
    if isinstance(index, bool) or not isinstance(index, int):
        raise ValueError("index must be an integer")
    length = len(items)
    if length == 0:
        raise IndexError("list is empty")
    if index < 0:
        index += length
    if index < 0 or index >= length:
        raise IndexError("index out of range")
    return items[index]

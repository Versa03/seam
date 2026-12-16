def chunk_list(items, size):
    """Split a list into consecutive chunks of length 'size'; raise ValueError unless size is positive."""
    if not isinstance(items, list):
        raise ValueError("items must be a list")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise ValueError("size must be a positive integer")
    chunks = []
    index = 0
    while index < len(items):
        chunks.append(items[index:index + size])
        index += size
    if not chunks:
        return []
    return chunks

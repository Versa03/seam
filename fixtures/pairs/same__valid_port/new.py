def valid_port(port: int, min_port: int = 1) -> str:
    if port < min_port:
        raise ValueError("low")
    if port > 65535:
        raise ValueError("high")
    return "port:" + str(port)

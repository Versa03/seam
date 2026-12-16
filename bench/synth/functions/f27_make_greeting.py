def make_greeting(name=None, greeting="Hello", excited=False):
    """Build a greeting; name and greeting are None or str, excited is bool; blank name becomes 'world'."""
    if name is not None and not isinstance(name, str):
        raise TypeError("name must be None or str")
    if greeting is not None and not isinstance(greeting, str):
        raise TypeError("greeting must be None or str")
    if not isinstance(excited, bool):
        raise TypeError("excited must be bool")
    if greeting is None or not greeting.strip():
        greeting = "Hello"
    if name is None:
        target = "world"
    else:
        target = name.strip()
        if not target:
            target = "world"
    if excited:
        return f"{greeting}, {target}!"
    return f"{greeting}, {target}."

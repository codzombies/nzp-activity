class Cog:
    @staticmethod
    def listener(*args, **kwargs):
        return lambda f: f


class Context:
    pass


def _identity(*args, **kwargs):
    return lambda f: f


guild_only = is_owner = bot_has_permissions = _identity


class _Group:
    def __init__(self, f):
        self.callback = f

    def command(self, *args, **kwargs):
        return lambda f: f


def hybrid_group(*args, **kwargs):
    return _Group


group = hybrid_group

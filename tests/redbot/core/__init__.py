import copy
from . import commands  # noqa: F401


class _Value:
    def __init__(self, store, key):
        self.store, self.key = store, key

    async def __call__(self):
        return copy.deepcopy(self.store[self.key])

    async def set(self, value):
        self.store[self.key] = value


class Config:
    def __init__(self):
        self._store = {}

    @classmethod
    def get_conf(cls, cog, identifier, force_registration=False):
        return cls()

    def register_global(self, **defaults):
        self._store.update(defaults)

    async def all(self):
        return copy.deepcopy(self._store)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _Value(self._store, name)

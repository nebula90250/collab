from dishka import AsyncContainer, make_async_container

from app.providers import ChainProvider, DbProvider, RequestProvider


def build_container() -> AsyncContainer:
    return make_async_container(DbProvider(), ChainProvider(), RequestProvider())
